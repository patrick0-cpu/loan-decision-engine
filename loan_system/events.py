"""Events: recording (with duplicate detection), claiming and reclaiming.

Every change to a case arrives as an event: a new application (an inbox file or page 3), a
reviewer's decision, a timer, a receiver confirmation, or an intervention from the Operations
page. The dashboard only records events; the worker applies them (rule 16).
"""
import uuid
from typing import Any, Optional

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import Event, log, utcnow


def _db_time(dt) -> str:
    """A UTC datetime in the exact text form SQLAlchemy stores in SQLite, for raw SQL."""
    return dt.astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")

TYPES = ("application_submitted", "review_decision", "notice_approval", "rerun_checks",
         "resume_run", "mark_stopped", "cancel_action", "retry_action", "pause_sending",
         "resume_sending", "review_deadline", "approval_expired", "receiver_confirmation",
         "workers_limit", "workers_pause", "workers_resume", "workers_selected",
         "emergency_stop", "emergency_resume")
# Events that process an application: application workers take them (one application each).
APPLICATION_TYPES = ("application_submitted", "rerun_checks", "resume_run")
# Worker controls: the supervisor (run.py) applies them; no worker takes them.
SUPERVISOR_TYPES = ("workers_limit", "workers_pause", "workers_resume", "workers_selected")


def new_event_id(prefix: str = "evt") -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def record(engine, event_id: str, type: str, source: str, payload: dict[str, Any],
           application_id: Optional[int] = None, actor: str = "code") -> tuple[Event, bool]:
    """Record an event. Returns (event, duplicate). A second event with an existing event_id is
    counted as a duplicate (count and time) and has no other effect."""
    if type not in TYPES:
        raise ValueError(f"unknown event type {type!r}")
    with Session(engine) as s:
        ev = Event(event_id=event_id, type=type, source=source, payload=payload,
                   application_id=application_id, status="pending")
        s.add(ev)
        log(s, "event", actor, f"event recorded: {type}", application_id, event_id=event_id,
            source=source)
        try:
            s.commit()
            s.refresh(ev)
            s.expunge(ev)
            return ev, False
        except IntegrityError:
            s.rollback()
    with Session(engine) as s:
        ev = s.scalars(select(Event).where(Event.event_id == event_id)).one()
        ev.duplicates += 1
        ev.last_duplicate_at = utcnow()
        log(s, "event", actor, f"duplicate event ignored: {type}", ev.application_id,
            event_id=event_id, source=source, duplicates=ev.duplicates,
            original_received_at=ev.received_at.isoformat())
        s.commit()
        s.refresh(ev)
        s.expunge(ev)
        return ev, True


def _type_filter(only, exclude) -> tuple[str, dict]:
    sql, params = "", {}
    if only:
        sql += " AND type IN (" + ", ".join(f":o{i}" for i in range(len(only))) + ")"
        params.update({f"o{i}": t for i, t in enumerate(only)})
    if exclude:
        sql += " AND type NOT IN (" + ", ".join(f":x{i}" for i in range(len(exclude))) + ")"
        params.update({f"x{i}": t for i, t in enumerate(exclude)})
    return sql, params


def claim_next(engine, only: Optional[tuple] = None, exclude: Optional[tuple] = None,
               worker_id: Optional[str] = None) -> Optional[Event]:
    """Claim the oldest pending event (of the given types) with one UPDATE ... WHERE status =
    'pending', so two workers can never take the same event. The claiming worker's id is stored
    on the event."""
    where, params = _type_filter(only, exclude)
    with engine.begin() as conn:
        row = conn.execute(text(
            "UPDATE events SET status = 'processing', claimed_at = :now, "
            "attempts = attempts + 1, worker_id = :worker "
            "WHERE id = (SELECT id FROM events WHERE status = 'pending'" + where +
            " ORDER BY id LIMIT 1) AND status = 'pending' RETURNING id"),
            {"now": _db_time(utcnow()), "worker": worker_id, **params}).first()
    if row is None:
        return None
    with Session(engine) as s:
        ev = s.get(Event, row[0])
        s.expunge(ev)
        return ev


def reclaim_stuck(engine) -> list[int]:
    """An event stuck in `processing` (its worker was killed) goes back to pending."""
    cutoff = _db_time(utcnow() - settings.duration("EVENT_CLAIM_TIMEOUT"))
    with engine.begin() as conn:
        rows = conn.execute(text(
            "UPDATE events SET status = 'pending' WHERE status = 'processing' "
            "AND claimed_at < :cutoff RETURNING id, event_id, application_id"),
            {"cutoff": cutoff}).all()
    if rows:
        with Session(engine) as s:
            for r in rows:
                log(s, "event", "code", "stuck event reclaimed", r[2], event_id=r[1])
            s.commit()
    return [r[0] for r in rows]


def pending_count(engine, only: Optional[tuple] = None) -> int:
    where, params = _type_filter(only, None)
    with engine.connect() as conn:
        return conn.execute(text("SELECT COUNT(*) FROM events WHERE status = 'pending'" + where),
                            params).scalar() or 0


def release(engine, worker_id: str) -> list[int]:
    """Put the events a stopped worker had claimed back to pending (Ctrl+C on the supervisor)."""
    with engine.begin() as conn:
        rows = conn.execute(text(
            "UPDATE events SET status = 'pending' WHERE status = 'processing' AND worker_id = :w "
            "RETURNING id, event_id, application_id"), {"w": worker_id}).all()
    if rows:
        with Session(engine) as s:
            for r in rows:
                log(s, "event", "code", "event released by a stopped worker", r[2], event_id=r[1],
                    worker_id=worker_id)
            s.commit()
    return [r[0] for r in rows]


def finish(engine, event_id: int, status: str, error: Optional[str] = None,
           application_id: Optional[int] = None) -> None:
    with Session(engine) as s:
        s.execute(update(Event).where(Event.id == event_id).values(
            status=status, processed_at=utcnow(), error=error,
            **({"application_id": application_id} if application_id else {})))
        s.commit()

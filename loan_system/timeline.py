"""The run timeline (F3): everything that happened in one run, in time order, read only from the
database (audit_log, events, approvals, outbox)."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from loan_system.db import Approval, AuditLog, Event, OutboxAction


@dataclass
class Entry:
    kind: str          # step, llm, kev, event, transition, approval, outbox, restart
    name: str
    start: datetime
    end: Optional[datetime]
    status: str        # done, failed, retried, rejected, duplicate, escalated, ...
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def duration(self) -> Optional[float]:
        return None if self.end is None else round((self.end - self.start).total_seconds(), 3)


def runs(s: Session, application_id: int) -> list[tuple[str, datetime, datetime, int]]:
    """(run_id, first, last, rows) for every run that wrote an audit row for the case."""
    rows = s.scalars(select(AuditLog).where(AuditLog.application_id == application_id,
                                            AuditLog.run_id.is_not(None))).all()
    out: dict[str, list] = {}
    for a in rows:
        r = out.setdefault(a.run_id, [a.created_at, a.created_at, 0])
        r[0], r[1], r[2] = min(r[0], a.created_at), max(r[1], a.created_at), r[2] + 1
    return sorted(((k, v[0], v[1], v[2]) for k, v in out.items()), key=lambda t: t[1])


def _iso(value) -> Optional[datetime]:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=__import__("datetime").timezone.utc)


def build(s: Session, application_id: int, run_id: str) -> list[Entry]:
    audit = s.scalars(select(AuditLog).where(AuditLog.run_id == run_id)
                      .order_by(AuditLog.id)).all()
    if not audit:
        return []
    t0, t1 = audit[0].created_at, audit[-1].created_at
    out: list[Entry] = []
    for a in audit:
        d = a.details or {}
        if a.step == "timeline" and a.action == "step finished":
            out.append(Entry("step", d.get("step_name", "?"), _iso(d.get("started_at")) or a.created_at,
                             _iso(d.get("ended_at")) or a.created_at, "done",
                             f"{d.get('duration_seconds')} s"))
        elif a.actor == "model" and a.action.startswith("llm call"):
            dur = d.get("duration_seconds") or 0
            status = "failed" if d.get("error") else ("retried" if d.get("retried") or
                                                       (d.get("attempt") or 1) > 1 else "done")
            out.append(Entry("llm", d.get("purpose", a.action), a.created_at - timedelta(seconds=dur),
                             a.created_at, status,
                             f"{d.get('model')} · in {d.get('input_tokens')} / out "
                             f"{d.get('output_tokens')} tokens · attempt {d.get('attempt', 1)}"
                             + (f" · error {d['error'][:80]}" if d.get("error") else ""), d))
        elif a.actor == "kev":
            dur = d.get("duration_seconds") or 0
            out.append(Entry("kev", d.get("purpose", a.action), a.created_at - timedelta(seconds=dur),
                             a.created_at, "failed" if d.get("error") else "done",
                             f"{d.get('questions', '')} question(s) · in {d.get('input_tokens')} tokens"
                             + (f" · error {d['error'][:80]}" if d.get("error") else ""), d))
        elif a.step == "state":
            to = d.get("state_to")
            status = "rejected" if a.action == "transition rejected" else (
                "escalated" if to in ("escalated", "awaiting_second_approval") else
                "failed" if to in ("failed", "expired") else "done")
            out.append(Entry("transition", a.action, a.created_at, None, status,
                             f"event {d.get('event')}" + (f" · {d.get('reason')}" if d.get("reason") else "")))
        elif a.step == "outbox":
            status = {"unconfirmed: no confirmation": "failed", "send failed; will retry": "retried",
                      "action failed; escalated": "failed"}.get(a.action, "done")
            out.append(Entry("outbox", a.action, a.created_at, None, status,
                             " · ".join(str(x) for x in (d.get("idempotency_key"), d.get("error"),
                                                          f"found={d['found']}" if "found" in d else None)
                                        if x)))
        elif a.step in ("officer_review", "approval", "intervention", "recovery", "review"):
            out.append(Entry("decision", a.action, a.created_at, None, "done", a.actor))
    # Events processed in this run, and duplicates of them.
    for e in s.scalars(select(Event).where(Event.run_id == run_id)).all():
        out.append(Entry("event", e.type, e.received_at, e.processed_at,
                         e.status, f"{e.source} · {e.event_id}"
                         + (f" · error {e.error[:80]}" if e.error else "")))
        if e.duplicates:
            out.append(Entry("event", f"{e.type} (duplicate ×{e.duplicates})", e.last_duplicate_at,
                             None, "duplicate", e.event_id))
    for ap in s.scalars(select(Approval).where(Approval.run_id == run_id)).all():
        state = "expired" if ap.expired_at else "used" if ap.used_at else "open"
        out.append(Entry("approval", f"{ap.action} → {ap.target}", ap.created_at,
                         ap.used_at or ap.expired_at, "failed" if ap.expired_at else "done",
                         f"{ap.decided_by} ({ap.role}) · {ap.decision} · hash {ap.content_hash[:12]} · "
                         f"expires {ap.expires_at:%Y-%m-%d %H:%M} · {state}"))
    for o in s.scalars(select(OutboxAction).where(OutboxAction.run_id == run_id)).all():
        out.append(Entry("outbox", f"{o.action} ({o.status})", o.created_at,
                         o.confirmed_at or o.updated_at,
                         "failed" if o.status in ("failed", "cancelled") else "done",
                         f"key {o.idempotency_key} · attempts {o.attempts} · lookups {o.lookups}"))
    # Restarts and reclaims that happened during the run (they belong to no run themselves).
    for a in s.scalars(select(AuditLog).where(
            AuditLog.created_at >= t0, AuditLog.created_at <= t1 + timedelta(hours=1),
            or_(AuditLog.action.in_(("worker started", "dashboard started")),
                (AuditLog.action == "stuck event reclaimed")
                & (AuditLog.application_id == application_id)))).all():
        if a.created_at <= max([x.start for x in out] + [t1]):
            out.append(Entry("restart", a.action, a.created_at, None, "done",
                             a.details.get("event_id", "") if a.details else ""))
    return sorted(out, key=lambda e: e.start)


def build_all(s: Session, application_id: int) -> list[Entry]:
    """Every run of the case in one timeline, with restarts between runs."""
    out: list[Entry] = []
    run_list = runs(s, application_id)
    for run_id, *_ in run_list:
        out += [e for e in build(s, application_id, run_id) if e.kind != "restart"]
    if run_list:
        # Starts shortly before the first run count too: the worker that picked the case up.
        t0, t1 = run_list[0][1] - timedelta(minutes=5), max(r[2] for r in run_list)
        for a in s.scalars(select(AuditLog).where(
                AuditLog.created_at >= t0, AuditLog.created_at <= t1,
                or_(AuditLog.action.in_(("worker started", "dashboard started")),
                    (AuditLog.action == "stuck event reclaimed")
                    & (AuditLog.application_id == application_id)))).all():
            out.append(Entry("restart", a.action, a.created_at, None, "done",
                             (a.details or {}).get("event_id", "")))
    return sorted(out, key=lambda e: e.start)

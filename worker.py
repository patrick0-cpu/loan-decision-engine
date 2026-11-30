"""The worker: applies events and executes approved external actions.

    python worker.py                       run continuously, every event type (tests, by hand)
    python worker.py --once                process everything pending, then exit (tests)
    python worker.py --role main --id worker-main    the permanent worker (started by run.py)
    python worker.py --role app --id worker-1        an application worker (started by run.py)

Roles: `main` takes everything that isn't processing an application (timers, the outbox,
reviewer decisions, approvals, controls) and always runs; `app` takes application events
(`events.APPLICATION_TYPES`) one at a time and exits when none is left, so the supervisor runs
one application worker per application in progress. Worker controls (`events.SUPERVISOR_TYPES`)
are applied by the supervisor, never by a worker. A worker stops between events when its stop
file exists (`RUN_STOP_FILE`, or `<RUN_STOP_FILE>-<id>` for that worker alone).

Each cycle: reclaim events stuck in `processing` (a worker was killed), pick up inbox files,
fire due timers (review deadline, approval expiry), apply pending events one at a time, and send
due outbox actions. The dashboard never does any of this itself (rule 16): it only records
events.
"""
import argparse
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import events
from loan_system import llm
from loan_system import outbox
from loan_system import settings
from loan_system.db import (Application, Approval, Control, Event, OutboxAction, get_engine, log,
                run_context, utcnow)
from loan_system.oversight import DecisionRefused, apply_decision, apply_notice_approval
from loan_system.state_machine import TransitionRejected, transition

WORKER_ACTOR = "code"
WORKER_ID: Optional[str] = None  # set by main(); stored on every event this worker claims


def say(text: str) -> None:
    """A log line (the supervisor prefixes it with the worker's id and the time)."""
    print(text, flush=True)


def stop_requested() -> bool:
    base = os.getenv("RUN_STOP_FILE")
    if not base:
        return False
    return Path(base).exists() or (WORKER_ID is not None and Path(f"{base}-{WORKER_ID}").exists())


class Rejected(Exception):
    """The event can't be applied in the case's current state (late or unexpected)."""


# ----------------------------------------------------------------------------- event sources

def ingest_inbox(engine) -> list[str]:
    """New-application files dropped into the inbox (a simulated webhook): `<name>.json` with an
    `event_id`, a `form`, and `documents` mapping doc_type to a file next to it."""
    inbox = settings.inbox_dir()
    processed = inbox / "processed"
    out = []
    for path in sorted(inbox.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            event_id = str(spec["event_id"])
        except (ValueError, KeyError) as exc:
            bad = processed / "invalid"
            bad.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(bad / path.name))
            with Session(engine) as s:
                log(s, "event", "code", "invalid inbox file", None, file=path.name, error=str(exc))
                s.commit()
            continue
        target = processed / event_id
        docs = {t: str(target / f) for t, f in (spec.get("documents") or {}).items()}
        payload = {"form": spec.get("form") or {}, "documents": docs,
                   "applicant_id": spec.get("applicant_id"), "inbox_file": path.name}
        _, duplicate = events.record(engine, event_id, "application_submitted", "inbox", payload)
        if target.exists():  # a duplicate whose original was already moved
            dup = processed / "duplicates" / f"{event_id}-{utcnow():%Y%m%dT%H%M%S%f}"
            dup.mkdir(parents=True, exist_ok=True)
            dest = dup
        else:
            target.mkdir(parents=True, exist_ok=True)
            dest = target
        for f in (spec.get("documents") or {}).values():
            src = inbox / f
            if src.exists():
                shutil.move(str(src), str(dest / f))
        shutil.move(str(path), str(dest / path.name))
        out.append(f"{event_id}{' (duplicate)' if duplicate else ''}")
    return out


def fire_timers(engine) -> list[str]:
    """Record timer events: a review deadline passed, or an approval expired unexecuted. Event
    ids are deterministic, so a timer fires once however many cycles see it."""
    now = utcnow()
    deadline = settings.duration("REVIEW_DEADLINE")
    fired = []
    with Session(engine) as s:
        waiting = s.scalars(select(Application).where(
            Application.status.in_(("in_review", "awaiting_second_approval")))).all()
        due = [(a.id, a.status_changed_at or a.created_at) for a in waiting
               if (a.status_changed_at or a.created_at) + deadline <= now]
        expiring = s.scalars(select(Approval).where(
            Approval.decision == "approved", Approval.used_at.is_(None),
            Approval.expired_at.is_(None), Approval.invalidated_at.is_(None))).all()
        expired = [(a.approval_id, a.application_id) for a in expiring if a.expires_at <= now]
    for app_id, since in due:
        _, dup = events.record(engine, f"deadline-{app_id}-{since:%Y%m%dT%H%M%S%f}",
                               "review_deadline", "timer", {"application_id": app_id,
                                                            "since": since.isoformat()},
                               application_id=app_id)
        if not dup:
            fired.append(f"review deadline #{app_id}")
    for approval_id, app_id in expired:
        _, dup = events.record(engine, f"expire-{approval_id}", "approval_expired", "timer",
                               {"approval_id": approval_id}, application_id=app_id)
        if not dup:
            fired.append(f"approval expired #{app_id}")
    return fired


# ----------------------------------------------------------------------------- handlers

def _scorer():
    from loan_system.risk_scorer import RiskScorer, latest_model_path
    return RiskScorer(latest_model_path())


def _llm_model() -> tuple[bool, Optional[str]]:
    ok = llm.available()
    return ok, llm.active_model() if ok else None


def handle_application_submitted(engine, ev: Event) -> Optional[int]:
    from loan_system.workflow import RUNNING_STATUSES, continue_application, start_application
    with Session(engine) as s:
        existing = s.scalars(select(Application).where(
            Application.source_event_id == ev.event_id)).first()
        existing = (existing.id, existing.status) if existing else None
    ok, model = _llm_model()
    if existing is not None:  # this event was claimed before (worker killed): continue it
        app_id, status = existing
        if status in RUNNING_STATUSES:
            continue_application(app_id, engine=engine, scorer=_scorer(), model=model,
                                 use_llm=ok)
        return app_id
    p = ev.payload
    files = {}
    for doc_type, path in (p.get("documents") or {}).items():
        f = Path(path)
        if f.exists():
            files[doc_type] = (f.name, f.read_bytes())
    app_id, missing = start_application(p.get("form") or {}, files, engine=engine,
                                        applicant_id=p.get("applicant_id"),
                                        source_event_id=ev.event_id)
    if p.get("staged_id"):  # bulk intake: the staged row shows the application id
        from loan_system import bulk
        bulk.link_application(engine, p["staged_id"], app_id)
    if not missing:
        try:
            continue_application(app_id, engine=engine, scorer=_scorer(), model=model,
                                 use_llm=ok)
        except Exception:
            with Session(engine) as s:
                app = s.get(Application, app_id)
                log(s, "workflow", "code", "workflow failed", app_id,
                    error=traceback.format_exc(limit=3))
                transition(s, app, "workflow_failed")
                s.commit()
            raise
    return app_id


def _app(s: Session, ev: Event) -> Application:
    app_id = ev.application_id or ev.payload.get("application_id")
    app = s.get(Application, app_id) if app_id else None
    if app is None:
        raise Rejected(f"no application {app_id!r}")
    return app


def handle_review_decision(engine, ev: Event) -> int:
    with Session(engine) as s:
        app = _app(s, ev)
        try:
            what = apply_decision(s, app, ev.payload)
        except (DecisionRefused, TransitionRejected) as exc:
            s.rollback()
            raise Rejected(str(exc))
        s.commit()
        return app.id


def handle_notice_approval(engine, ev: Event) -> int:
    with Session(engine) as s:
        app = _app(s, ev)
        if app.status != "denied":
            raise Rejected(f"the case is {app.status}, not denied")
        try:
            apply_notice_approval(s, app, ev.payload)
        except (DecisionRefused, TransitionRejected) as exc:
            s.rollback()
            raise Rejected(str(exc))
        s.commit()
        return app.id


def handle_rerun(engine, ev: Event) -> int:
    from loan_system.workflow import rerun_checks
    with Session(engine) as s:
        app_id = _app(s, ev).id
    ok, model = _llm_model()
    try:
        rerun_checks(app_id, ev.payload["officer"], engine=engine, scorer=_scorer(),
                     model=model, use_llm=ok)
    except ValueError as exc:
        raise Rejected(str(exc))
    return app_id


def handle_resume(engine, ev: Event) -> int:
    from loan_system.workflow import RUNNING_STATUSES, resume
    with Session(engine) as s:
        app = _app(s, ev)
        if app.status not in RUNNING_STATUSES:
            raise Rejected(f"the case is {app.status}; only a run in progress can be resumed")
        app_id = app.id
    ok, model = _llm_model()
    resume(app_id, ev.payload["officer"], engine=engine, scorer=_scorer(), model=model,
           use_llm=ok)
    return app_id


def handle_mark_stopped(engine, ev: Event) -> int:
    from loan_system.workflow import mark_stopped
    with Session(engine) as s:
        app_id = _app(s, ev).id
    try:
        mark_stopped(app_id, ev.payload["officer"], engine=engine)
    except TransitionRejected as exc:
        raise Rejected(str(exc))
    return app_id


def _action(s: Session, ev: Event) -> OutboxAction:
    a = s.get(OutboxAction, ev.payload.get("action_id"))
    if a is None:
        raise Rejected(f"no outbox action {ev.payload.get('action_id')!r}")
    return a


def handle_cancel_action(engine, ev: Event) -> int:
    officer = ev.payload["officer"]
    with Session(engine) as s:
        a = _action(s, ev)
        if a.status != "pending" or a.attempts:
            raise Rejected(f"action is {a.status} after {a.attempts} attempt(s); only an action "
                           "not sent yet can be cancelled")
        a.status, a.last_error, a.updated_at = "cancelled", f"cancelled by {officer}", utcnow()
        for ap in s.scalars(select(Approval).where(Approval.application_id == a.application_id,
                                                   Approval.content_hash == a.content_hash)):
            if ap.invalidated_at is None:
                ap.invalidated_at, ap.invalid_reason = utcnow(), f"cancelled by {officer}"
        log(s, "intervention", f"human:{officer}", "cancelled outbox action", a.application_id,
            action_id=a.action_id, idempotency_key=a.idempotency_key)
        app = s.get(Application, a.application_id)
        others = [o for o in app.outbox if o.action_id != a.action_id
                  and o.status in ("pending", "sending", "unconfirmed")]
        for o in others:  # the rest of the same approval goes back too: the case is reviewed again
            if o.attempts == 0 and o.status == "pending":
                o.status, o.last_error = "cancelled", f"cancelled with {a.action} by {officer}"
        if app.status == "actions_pending":
            transition(s, app, "action_cancelled", f"human:{officer}")
        s.commit()
        return a.application_id


def handle_retry_action(engine, ev: Event) -> int:
    officer = ev.payload["officer"]
    with Session(engine) as s:
        a = _action(s, ev)
        if a.status != "failed":
            raise Rejected(f"action is {a.status}; only a failed action can be retried")
        a.status, a.attempts, a.next_attempt_at = "pending", 0, utcnow()
        a.last_error = f"retried by {officer} after: {a.last_error}"
        log(s, "intervention", f"human:{officer}", "retried failed outbox action",
            a.application_id, action_id=a.action_id, idempotency_key=a.idempotency_key)
        app = s.get(Application, a.application_id)
        still_failed = [o for o in app.outbox if o.status == "failed" and o.action_id != a.action_id]
        # The case leaves `failed` only when no failed action is left to retry.
        if app.status == "failed" and not still_failed:
            transition(s, app, "retry_action", f"human:{officer}")
        s.commit()
        return a.application_id


def handle_pause(engine, ev: Event, paused: bool) -> None:
    officer = ev.payload["officer"]
    with Session(engine) as s:
        row = s.get(Control, "sending_paused") or Control(key="sending_paused")
        row.value, row.updated_at, row.updated_by = paused, utcnow(), officer
        s.merge(row)
        log(s, "intervention", f"human:{officer}",
            "paused sending" if paused else "resumed sending", None)
        s.commit()


def handle_review_deadline(engine, ev: Event) -> int:
    with Session(engine) as s:
        app = _app(s, ev)
        since = ev.payload.get("since")
        current = (app.status_changed_at or app.created_at).isoformat()
        if app.status not in ("in_review", "awaiting_second_approval") or since != current:
            raise Rejected(f"late timer: the case is {app.status} since {current}")
        transition(s, app, "review_deadline", "code",
                   deadline_hours=settings.duration("REVIEW_DEADLINE").total_seconds() / 3600)
        s.commit()
        return app.id


def handle_approval_expired(engine, ev: Event) -> int:
    with Session(engine) as s:
        ap = s.get(Approval, ev.payload["approval_id"])
        if ap is None or ap.used_at is not None or ap.expired_at is not None:
            raise Rejected("approval already used or expired")
        app = s.get(Application, ap.application_id)
        same = s.scalars(select(Approval).where(Approval.application_id == app.id,
                                                Approval.content_hash == ap.content_hash,
                                                Approval.used_at.is_(None))).all()
        for a in same:
            a.expired_at = utcnow()
        cancelled = []
        for o in app.outbox:
            if o.content_hash == ap.content_hash and o.status == "pending":
                o.status, o.last_error = "cancelled", "approval expired before execution"
                cancelled.append(o.action_id)
        log(s, "approval", "code", "approval expired before execution", app.id,
            approvals=[a.approval_id for a in same], cancelled_actions=cancelled)
        if app.status in ("approved", "actions_pending", "awaiting_second_approval", "escalated"):
            transition(s, app, "approval_expired")
        s.commit()
        return app.id


def handle_emergency(engine, ev: Event) -> None:
    """The emergency stop or its resume (the supervisor may apply it first; the claim is atomic)."""
    from loan_system import emergency
    with Session(engine) as s:
        result = emergency.apply(s, ev)
        s.commit()
    if result.startswith("refused"):
        raise Rejected(result)
    return None


HANDLERS = {
    "application_submitted": handle_application_submitted,
    "emergency_stop": handle_emergency,
    "emergency_resume": handle_emergency,
    "review_decision": handle_review_decision,
    "notice_approval": handle_notice_approval,
    "rerun_checks": handle_rerun,
    "resume_run": handle_resume,
    "mark_stopped": handle_mark_stopped,
    "cancel_action": handle_cancel_action,
    "retry_action": handle_retry_action,
    "pause_sending": lambda engine, ev: handle_pause(engine, ev, True),
    "resume_sending": lambda engine, ev: handle_pause(engine, ev, False),
    "review_deadline": handle_review_deadline,
    "approval_expired": handle_approval_expired,
    "receiver_confirmation": lambda engine, ev: ev.application_id,  # recorded for the timeline
}


def process(engine, ev: Event) -> str:
    """Apply one claimed event in its own run. Rejections and failures are recorded."""
    with run_context() as run_id:
        with Session(engine) as s:
            row = s.get(Event, ev.id)
            row.run_id = run_id
            s.commit()
        try:
            app_id = HANDLERS[ev.type](engine, ev)
            events.finish(engine, ev.id, "done", application_id=app_id)
            return "done"
        except (Rejected, TransitionRejected) as exc:
            with Session(engine) as s:
                log(s, "event", "code", f"event rejected: {ev.type}", ev.application_id,
                    event_id=ev.event_id, reason=str(exc))
                s.commit()
            events.finish(engine, ev.id, "rejected", error=str(exc))
            return f"rejected: {exc}"
        except Exception as exc:  # noqa: BLE001 - recorded, the worker keeps going
            with Session(engine) as s:
                log(s, "event", "code", f"event failed: {ev.type}", ev.application_id,
                    event_id=ev.event_id, error=f"{type(exc).__name__}: {exc}")
                s.commit()
            events.finish(engine, ev.id, "failed", error=f"{type(exc).__name__}: {exc}")
            return f"failed: {exc}"


def send_outbox(engine) -> list[tuple[str, str]]:
    """Send due actions, each in the run that approved it."""
    with Session(engine) as s:
        if outbox.sending_paused(s):
            return []
    done = []
    for action_id in outbox.due_actions(engine):
        a = outbox.find(engine, action_id)
        with run_context(a.run_id):
            done.append((action_id, outbox.process_action(engine, action_id)))
    return done


def _handle(engine, ev: Event, verbose: bool) -> str:
    if verbose:
        say(f"claimed event {ev.type} {ev.event_id}")
    t0 = time.monotonic()
    result = process(engine, ev)
    if verbose:
        say(f"event {ev.type} {ev.event_id}: {result} ({time.monotonic() - t0:.1f} s)")
    return result


def cycle(engine, verbose: bool = False, role: str = "all") -> dict:
    """One cycle. `all`: every event type except worker controls; `main`: everything except
    application events and worker controls."""
    from loan_system import emergency
    with Session(engine) as s:
        stopped = emergency.active(s)   # the emergency stop: no new application is started
    exclude = events.SUPERVISOR_TYPES + (events.APPLICATION_TYPES if role == "main" or stopped else ())
    report = {"reclaimed": events.reclaim_stuck(engine), "inbox": ingest_inbox(engine),
              "timers": fire_timers(engine), "events": [], "outbox": []}
    while not stop_requested() and (
            ev := events.claim_next(engine, exclude=exclude, worker_id=WORKER_ID)) is not None:
        result = _handle(engine, ev, verbose)
        report["events"].append((ev.type, ev.event_id, result))
    report["outbox"] = send_outbox(engine)
    if verbose:
        for action_id, result in report["outbox"]:
            print(f"  outbox {action_id[:8]}: {result}", flush=True)
    return report


def started(engine, mode: str) -> None:
    """A worker start is recorded, so a run's timeline shows restarts."""
    with Session(engine) as s:
        log(s, "worker", "code", "worker started", None, mode=mode, pid=os.getpid(),
            worker_id=WORKER_ID)
        s.commit()


def run_applications(engine, verbose: bool = True) -> int:
    """An application worker: take application events one at a time, in order, and exit when
    none is left (or when asked to stop between events). Returns how many it processed."""
    done = 0
    idle_checks = 0
    from loan_system import emergency
    while not stop_requested():
        with Session(engine) as s:
            if emergency.active(s):   # finish nothing new: the current application is done
                say("emergency stop: taking no new application")
                break
        ev = events.claim_next(engine, only=events.APPLICATION_TYPES, worker_id=WORKER_ID)
        if ev is None:
            idle_checks += 1
            if idle_checks >= 3:  # nothing waiting for about a second: this worker is done
                break
            time.sleep(0.4)
            continue
        idle_checks = 0
        _handle(engine, ev, verbose)
        done += 1
    return done


def run_once(engine=None, verbose: bool = False, max_cycles: int = 10) -> list[dict]:
    """Process everything pending (confirmations recorded during a cycle need another)."""
    engine = engine or get_engine()
    started(engine, "once")
    reports = []
    for _ in range(max_cycles):
        r = cycle(engine, verbose)
        reports.append(r)
        if not (r["events"] or r["inbox"] or r["timers"] or r["reclaimed"]):
            break
    return reports


def open_engine(attempts: int = 10):
    """The engine, retried for a few seconds: right after a worker is killed, Windows can take
    about a second to release its SQLite file handles ("disk I/O error")."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    for attempt in range(1, attempts + 1):
        try:
            engine = get_engine()
            with engine.connect() as c:
                c.execute(text("select count(*) from applications"))
            return engine
        except OperationalError:
            if attempt == attempts:
                raise
            time.sleep(1)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--once", action="store_true", help="process what's pending and exit")
    p.add_argument("--role", choices=["all", "main", "app"], default="all")
    p.add_argument("--id", help="worker id, shown in the logs and stored on claimed events")
    args = p.parse_args()
    global WORKER_ID
    WORKER_ID = args.id or (None if args.role == "all" else f"worker-{args.role}-{os.getpid()}")
    engine = open_engine()
    if args.once:
        run_once(engine, verbose=True)
        return
    if args.role == "app":
        started(engine, "application")
        say(f"{WORKER_ID} started (pid {os.getpid()}): application events")
        n = run_applications(engine)
        say(f"{WORKER_ID} exits: {n} application event(s) processed, none waiting")
        return
    poll = settings.number("WORKER_POLL_SECONDS")
    started(engine, "loop" if args.role == "all" else "main")
    say(f"{WORKER_ID or 'worker'} running (every {poll:g}s, role {args.role}). Ctrl+C to stop.")
    while not stop_requested():
        try:
            cycle(engine, verbose=True, role=args.role)
        except Exception:  # noqa: BLE001 - one bad cycle must not stop the worker
            traceback.print_exc()
        for _ in range(int(poll * 10)):
            if stop_requested():
                break
            time.sleep(0.1)
    say(f"{WORKER_ID or 'worker'} stopped")


if __name__ == "__main__":
    sys.exit(main())

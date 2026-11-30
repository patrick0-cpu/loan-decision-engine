"""Sending approved external actions safely (Part E).

Each outbox action has an idempotency key. The worker:
1. re-checks the approval (exists, approved, unexpired, content hash matches, not used);
2. marks the action `sending` and commits *before* calling the receiver, so a worker killed
   mid-send leaves a record that the send may have happened;
3. on a timeout or lost confirmation marks it `unconfirmed`, and asks the receiver with
   `lookup(key)` before any retry: if the receiver has it, it is `confirmed` (no second effect);
4. retries at most RECEIVER_MAX_ATTEMPTS times with an increasing delay, then marks it `failed`
   and escalates the case.
When all of a case's actions are confirmed, the case moves to `completed`.
"""
from datetime import timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import events
from loan_system import receiver
from loan_system import settings
from loan_system.db import Application, Approval, Control, OutboxAction, log, utcnow
from loan_system.oversight import approval_problems
from loan_system.state_machine import transition_or_log

SENDERS = {"book_loan": receiver.book_loan, "send_notice": receiver.send_notice}


def sending_paused(s: Session) -> bool:
    """Sending is paused (an Operations intervention) or the emergency stop is on."""
    from loan_system import emergency
    row = s.get(Control, "sending_paused")
    return bool(row and row.value) or emergency.active(s)


def _confirm(s: Session, action: OutboxAction, result: dict, via: str) -> None:
    action.status, action.confirmed_at, action.updated_at = "confirmed", utcnow(), utcnow()
    action.last_error = None
    log(s, "outbox", "code", f"confirmed ({via})", action.application_id,
        action_id=action.action_id, idempotency_key=action.idempotency_key,
        reference=result.get("reference"), attempts=action.attempts, lookups=action.lookups)


def _record_confirmation(engine, action: OutboxAction, result: dict, via: str) -> None:
    """A receiver confirmation is also an event, so the timeline shows when it arrived."""
    events.record(engine, f"confirm-{action.idempotency_key}", "receiver_confirmation",
                  "receiver", {"action_id": action.action_id,
                               "idempotency_key": action.idempotency_key,
                               "reference": result.get("reference"), "via": via},
                  application_id=action.application_id)


def _maybe_complete(s: Session, app: Application) -> None:
    rows = [a for a in app.outbox if a.status != "cancelled"]
    if rows and all(a.status == "confirmed" for a in rows):
        if app.status == "failed":  # the last failed action was retried and confirmed
            transition_or_log(s, app, "retry_action")
        transition_or_log(s, app, "all_confirmed")


def _fail(s: Session, action: OutboxAction, error: str) -> None:
    action.status, action.last_error, action.updated_at = "failed", error, utcnow()
    app = s.get(Application, action.application_id)
    log(s, "outbox", "code", "action failed; escalated", app.id, action_id=action.action_id,
        idempotency_key=action.idempotency_key, attempts=action.attempts, error=error)
    if app.status == "actions_pending":  # already failed if another action failed first
        transition_or_log(s, app, "action_failed")


def process_action(engine, action_id: str) -> str:
    """Advance one outbox action by one step, inside a TOOL span ("outbox send") when tracing
    is on. Returns what happened."""
    from loan_system import tracing
    with tracing.span("outbox send", "TOOL", action_id=action_id) as sp:
        result = _process_action(engine, action_id)
        sp.set(result=result)
        return result


def _process_action(engine, action_id: str) -> str:
    max_attempts = int(settings.number("RECEIVER_MAX_ATTEMPTS"))
    base_delay = settings.number("RECEIVER_RETRY_DELAY_SECONDS")
    with Session(engine) as s:
        action = s.get(OutboxAction, action_id)
        app = s.get(Application, action.application_id)

        # A send that may already have happened is looked up before anything else.
        if action.status in ("unconfirmed", "sending"):
            action.lookups += 1
            found = receiver.lookup(action.idempotency_key)
            log(s, "outbox", "code", "lookup after unconfirmed send", app.id,
                action_id=action.action_id, idempotency_key=action.idempotency_key,
                found=found is not None, previous_status=action.status)
            if found is not None:
                _confirm(s, action, found, "lookup")
                s.commit()
                _record_confirmation(engine, action, found, "lookup")
                s.refresh(app)
                _maybe_complete(s, app)
                s.commit()
                return "confirmed by lookup"
            if action.attempts >= max_attempts:
                _fail(s, action, f"not processed after {action.attempts} attempts")
                s.commit()
                return "failed"
            action.status = "pending"  # not processed: safe to send again with the same key
            s.commit()

        if action.status != "pending":
            return f"skipped ({action.status})"

        # Control 2 (rule 28): who approved, checked against the users table at execution time.
        from loan_system.oversight import authorization_problems
        denied = authorization_problems(s, action)
        if denied:
            reason = "; ".join(denied)
            action.status, action.last_error, action.updated_at = "blocked", f"AUTHORIZATION_FAILED: {reason}", utcnow()
            log(s, "outbox", "code", f"AUTHORIZATION_FAILED: {reason}", app.id, action_id=action.action_id,
                idempotency_key=action.idempotency_key, problems=denied, sent=False)
            # The case's other actions for the same content (the approval notice) are blocked too:
            # nothing of this approval goes out.
            for other in s.scalars(select(OutboxAction).where(
                    OutboxAction.application_id == app.id, OutboxAction.content_hash == action.content_hash,
                    OutboxAction.action_id != action.action_id, OutboxAction.status == "pending")):
                other.status, other.updated_at = "blocked", utcnow()
                other.last_error = f"AUTHORIZATION_FAILED: blocked with {action.action}"
                log(s, "outbox", "code", f"AUTHORIZATION_FAILED: blocked with {action.action}", app.id,
                    action_id=other.action_id, idempotency_key=other.idempotency_key, sent=False)
            transition_or_log(s, app, "authorization_failed", reason=reason)
            s.commit()
            return f"blocked: AUTHORIZATION_FAILED: {reason}"

        # Rule 17: the approval is checked again at execution time.
        problems = approval_problems(s, action)
        if problems:
            action.status, action.last_error, action.updated_at = "cancelled", "; ".join(problems), utcnow()
            for a in s.scalars(select(Approval).where(Approval.application_id == app.id,
                                                      Approval.content_hash == action.content_hash)):
                if a.invalidated_at is None and a.expired_at is None:
                    a.invalidated_at, a.invalid_reason = utcnow(), "; ".join(problems)
            log(s, "outbox", "code", "not executed: approval no longer valid", app.id,
                action_id=action.action_id, problems=problems)
            s.commit()
            return "not executed: " + "; ".join(problems)

        approval = s.get(Approval, action.approval_id)
        action.status, action.attempts = "sending", action.attempts + 1
        action.sent_at = action.updated_at = utcnow()
        if approval.used_at is None:
            approval.used_at = utcnow()
        log(s, "outbox", "code", "sending", app.id, action_id=action.action_id,
            idempotency_key=action.idempotency_key, attempt=action.attempts, target=action.target)
        s.commit()  # before the call: a crash from here on is recoverable by lookup

        try:
            result = SENDERS[action.action](action.idempotency_key,
                                            dict(action.payload, idempotency_key=action.idempotency_key))
        except receiver.ReceiverTimeout as exc:
            action.status, action.last_error, action.updated_at = "unconfirmed", str(exc), utcnow()
            log(s, "outbox", "code", "unconfirmed: no confirmation", app.id,
                action_id=action.action_id, idempotency_key=action.idempotency_key, error=str(exc))
            s.commit()
            return "unconfirmed"
        except receiver.ReceiverError as exc:
            if action.attempts >= max_attempts:
                _fail(s, action, str(exc))
                s.commit()
                return "failed"
            delay = base_delay * 2 ** (action.attempts - 1)
            action.status, action.last_error = "pending", str(exc)
            action.next_attempt_at = action.updated_at = utcnow() + timedelta(seconds=delay)
            log(s, "outbox", "code", "send failed; will retry", app.id,
                action_id=action.action_id, attempt=action.attempts, retry_in_seconds=delay,
                error=str(exc))
            s.commit()
            return f"retry in {delay:.0f}s"
        _confirm(s, action, result, "send")
        s.commit()
        _record_confirmation(engine, action, result, "send")
        s.refresh(app)
        _maybe_complete(s, app)
        s.commit()
        return "confirmed"


def due_actions(engine) -> list[str]:
    now = utcnow()
    with Session(engine) as s:
        rows = s.scalars(select(OutboxAction).where(
            OutboxAction.status.in_(("pending", "unconfirmed", "sending")))
            .order_by(OutboxAction.created_at)).all()
        return [a.action_id for a in rows
                if a.status != "pending" or a.next_attempt_at is None or a.next_attempt_at <= now]


def send_due(engine) -> list[tuple[str, str]]:
    """Advance every due action, unless sending is paused."""
    with Session(engine) as s:
        if sending_paused(s):
            return []
    out = []
    for action_id in due_actions(engine):
        out.append((action_id, process_action(engine, action_id)))
    return out


def counts(engine) -> dict[str, int]:
    with Session(engine) as s:
        rows = s.scalars(select(OutboxAction)).all()
        out: dict[str, int] = {}
        for a in rows:
            out[a.status] = out.get(a.status, 0) + 1
        return out


def find(engine, action_id: str) -> Optional[OutboxAction]:
    with Session(engine) as s:
        a = s.get(OutboxAction, action_id)
        if a is not None:
            s.expunge(a)
        return a

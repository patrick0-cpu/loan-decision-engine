"""The application state machine (rule 19): every status change goes through transition().

A transition the table doesn't allow is rejected and logged, never applied. "Interrupted" is
not a state: it is derived (a run stuck in `processing` with no progress, see workflow.py).
"""
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from loan_system.db import APPLICATION_STATUSES, Application, log, utcnow

# Cases a person can decide on (the review queue).
REVIEWABLE = ("in_review", "escalated", "expired")
FINAL = ("completed", "pending_applicant", "stopped_incomplete")


@dataclass(frozen=True)
class Rule:
    state: str
    event: str
    next_state: str
    condition: str


TRANSITIONS: list[Rule] = [
    # intake and processing
    Rule("submitted", "incomplete", "stopped_incomplete", "a required document is missing or rejected"),
    Rule("submitted", "start_processing", "processing", "the application is complete"),
    Rule("processing", "workflow_complete", "in_review", "steps 1 to 9 finished"),
    Rule("processing", "workflow_failed", "failed", "a step raised an error the workflow can't recover from"),
    Rule("processing", "mark_stopped", "stopped_incomplete", "an interrupted run is closed by an officer"),
    # review
    Rule("in_review", "review_deadline", "escalated", "waiting longer than REVIEW_DEADLINE_HOURS"),
    Rule("in_review", "officer_approve", "approved", "loan at or below SECOND_APPROVAL_ABOVE and the decision agrees with the recommendation (or it was refer)"),
    Rule("in_review", "officer_approve_needs_second", "awaiting_second_approval", "loan above SECOND_APPROVAL_ABOVE"),
    Rule("in_review", "senior_approve", "approved", "a senior officer approves directly (a loan at or below SECOND_APPROVAL_ABOVE)"),
    Rule("in_review", "senior_deny", "denied", "a senior officer denies directly"),
    Rule("in_review", "officer_disagrees", "escalated", "the officer's decision differs from the official recommendation"),
    Rule("in_review", "officer_deny", "denied", "the officer denies (reason codes required)"),
    Rule("in_review", "request_info", "pending_applicant", "the officer asks the applicant for more information"),
    Rule("in_review", "rerun_checks", "processing", "an officer reruns steps 3 to 9 after a correction"),
    # escalation: a senior officer decides
    Rule("escalated", "senior_approve", "approved", "a senior officer approves"),
    Rule("escalated", "senior_approve_needs_second", "awaiting_second_approval", "loan above SECOND_APPROVAL_ABOVE with no approval yet from another user"),
    Rule("escalated", "senior_deny", "denied", "a senior officer denies (reason codes required)"),
    Rule("escalated", "request_info", "pending_applicant", "a senior officer asks for more information"),
    Rule("escalated", "rerun_checks", "processing", "an officer reruns steps 3 to 9 after a correction"),
    Rule("escalated", "approval_expired", "expired", "an approval wasn't executed before it expired"),
    # second approval for large loans
    Rule("awaiting_second_approval", "senior_approve", "approved", "the senior officer approves too"),
    Rule("awaiting_second_approval", "senior_deny", "denied", "the senior officer refuses"),
    Rule("awaiting_second_approval", "review_deadline", "escalated", "no second approval within REVIEW_DEADLINE_HOURS"),
    Rule("awaiting_second_approval", "approval_expired", "expired", "the first approval expired before the second"),
    # execution
    Rule("approved", "actions_queued", "actions_pending", "the approved actions are in the outbox"),
    Rule("approved", "approval_expired", "expired", "an approval wasn't executed before it expired"),
    Rule("denied", "notice_approved", "actions_pending", "the adverse action notice is approved"),
    Rule("actions_pending", "all_confirmed", "completed", "every outbox action of the case is confirmed"),
    Rule("actions_pending", "action_failed", "failed", "an action failed RECEIVER_MAX_ATTEMPTS times"),
    Rule("actions_pending", "action_cancelled", "in_review", "an officer cancels a pending action"),
    Rule("actions_pending", "authorization_failed", "escalated", "the approver's role or the separation of duties fails at execution (nothing sent)"),
    Rule("actions_pending", "approval_expired", "expired", "an approval wasn't executed before it expired"),
    Rule("failed", "retry_action", "actions_pending", "an officer retries a failed action"),
    Rule("failed", "rerun_checks", "processing", "an officer reruns the checks of a failed run"),
    # an expired approval sends the case back to the queue: it is decided again like a review
    Rule("expired", "officer_approve", "approved", "as from in_review"),
    Rule("expired", "officer_approve_needs_second", "awaiting_second_approval", "as from in_review"),
    Rule("expired", "officer_disagrees", "escalated", "as from in_review"),
    Rule("expired", "officer_deny", "denied", "as from in_review"),
    Rule("expired", "senior_approve", "approved", "a senior officer approves again"),
    Rule("expired", "senior_deny", "denied", "a senior officer denies"),
    Rule("expired", "request_info", "pending_applicant", "as from in_review"),
]
ALLOWED = {(r.state, r.event): r for r in TRANSITIONS}
assert all(r.state in APPLICATION_STATUSES and r.next_state in APPLICATION_STATUSES
           for r in TRANSITIONS)


class TransitionRejected(Exception):
    """An event asked for a transition the state machine doesn't allow."""


def can(app: Application, event: str) -> bool:
    return (app.status, event) in ALLOWED


def transition(session: Session, app: Application, event: str, actor: str = "code",
               **details) -> str:
    """Apply `event` to the application, or reject and log it. Returns the new state."""
    rule = ALLOWED.get((app.status, event))
    if rule is None:
        log(session, "state", actor, "transition rejected", app.id, state=app.status,
            event=event, reason=f"event {event!r} is not allowed in state {app.status!r}",
            **details)
        raise TransitionRejected(f"application #{app.id}: event {event!r} is not allowed in "
                                 f"state {app.status!r}")
    old = app.status
    app.status = rule.next_state
    app.status_changed_at = utcnow()
    log(session, "state", actor, f"{old} -> {rule.next_state}", app.id, state_from=old,
        state_to=rule.next_state, event=event, **details)
    return rule.next_state


def transition_or_log(session: Session, app: Application, event: str, actor: str = "code",
                      **details) -> Optional[str]:
    """transition(), returning None instead of raising when the event isn't allowed."""
    try:
        return transition(session, app, event, actor, **details)
    except TransitionRejected:
        return None

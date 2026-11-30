"""Human oversight: proposed actions, notice templates, approvals, and escalation.

The reviewer sees the proposed external action with its full content before approving. The
approval is bound to the action, the target, a content hash (the notice text, the loan payload
and the snapshot hash) and an expiry (rule 17). Approving writes the approval and the outbox
actions in one transaction; the worker checks the approval again when it executes the action.
"""
import hashlib
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import Application, Approval, OfficerReview, OutboxAction, log, utcnow
from loan_system.snapshot import canonical
from loan_system.state_machine import transition

ROLES = ("loan_officer", "senior_officer", "admin")   # roles a decision event may carry
SENIOR = ("senior_officer", "admin")
ROLE_LABELS = {"loan_officer": "Loan officer", "senior_officer": "Senior officer",
               "admin": "Administrator", "viewer": "Viewer"}

# Plain-language reasons for the adverse action notice.
REASON_TEXT = {
    "INCOME_MISSING": "We could not verify any income.",
    "PAYMENT_TO_INCOME_HIGH": "The monthly payment would be high compared with your income.",
    "LOAN_TO_INCOME_HIGH": "The loan amount is high compared with your income.",
    "CREDIT_SCORE_BELOW_MINIMUM": "Your credit score is below our minimum.",
    "PREVIOUS_DEFAULT_ON_FILE": "A previous loan default is on file.",
    "RATIO_INCONSISTENT": "The information on the application was inconsistent.",
    "INCOME_MISMATCH": "The income on your documents does not match the income you stated.",
    "DEPOSITS_INCOME_INCONSISTENT": "The deposits on your bank statement do not match the income "
                                    "you stated.",
    "PAY_FREQUENCY_INCONSISTENT": "The pay schedule on your pay stub does not match the deposits "
                                  "on your bank statement.",
    "EMPLOYER_NAME_INCONSISTENT": "The employer named on your documents is not the same.",
    "DOCUMENT_TYPE_MISMATCH": "A document you uploaded is not the kind of document requested.",
    "DOCUMENT_NAME_MISMATCH": "A document you uploaded belongs to someone else.",
    "DOCUMENT_UNREADABLE": "A document you uploaded is incomplete or can't be read.",
    "DOCUMENT_CHECK_DISAGREES": "A document you uploaded needs to be checked again.",
    "UNTRUSTED_CONTENT": "A document or the application contained text we could not accept.",
    "INSUFFICIENT_INCOME": "Your income is insufficient for the amount requested.",
    "HIGH_DEBT_BURDEN": "Your debt burden would be too high.",
    "WEAK_CREDIT_HISTORY": "Your credit history is limited or weak.",
    "INCOMPLETE_DOCUMENTATION": "The documentation provided was incomplete.",
    "UNVERIFIED_INCOME": "We could not verify your income.",
    "OFFICER_JUDGMENT": "The application did not meet our lending criteria.",
}


def reason_text(code: str) -> str:
    if code.startswith("MODEL_DRIVER:"):
        return "Our risk assessment of the application."
    return REASON_TEXT.get(code, "The application did not meet our lending criteria.")


def needs_second_approval(app: Application) -> bool:
    return app.loan_amount > settings.number("SECOND_APPROVAL_ABOVE")


def _calc(app: Application, metric: str) -> Optional[float]:
    return next((c.value for c in app.current_calculations if c.metric == metric), None)


def _term(app: Application) -> int:
    return app.term_months or 36


def approval_notice(app: Application) -> str:
    payment = _calc(app, "monthly_payment")
    return (f"SAMPLE NOTICE - NOT A REAL DOCUMENT\n\n"
            f"Dear {app.applicant.full_name},\n\n"
            f"Your loan application #{app.id} has been approved.\n"
            f"Amount: ${app.loan_amount:,.2f} ({app.loan_intent})\n"
            f"Interest rate: {app.interest_rate}% per year\n"
            f"Term: {_term(app)} months\n"
            + (f"Estimated monthly payment: ${payment:,.2f}\n" if payment is not None else "")
            + "\nThe funds will be made available once the loan is booked.\n")


def adverse_notice(app: Application, reason_codes: list[str]) -> str:
    reasons = list(dict.fromkeys(reason_text(c) for c in reason_codes))[:4]
    lines = "\n".join(f"{i + 1}. {r}" for i, r in enumerate(reasons))
    return (f"SAMPLE NOTICE - NOT A REAL DOCUMENT\n\n"
            f"Dear {app.applicant.full_name},\n\n"
            f"We are unable to approve your loan application #{app.id} for "
            f"${app.loan_amount:,.2f}.\n\n"
            f"The principal reasons for our decision:\n{lines}\n\n"
            "You have the right to request the specific reasons for this decision and a copy of "
            "any information we relied on, within 60 days of this notice.\n")


def loan_payload(app: Application, snapshot_hash: Optional[str]) -> dict[str, Any]:
    return {"application_id": app.id, "applicant_id": app.applicant_id,
            "applicant_name": app.applicant.full_name, "amount": app.loan_amount,
            "interest_rate": app.interest_rate, "term_months": _term(app),
            "loan_intent": app.loan_intent,
            "monthly_payment": _calc(app, "monthly_payment"), "snapshot_hash": snapshot_hash}


def proposal(app: Application, kind: str, reason_codes: Optional[list[str]] = None) -> dict:
    """What an approval would authorize. kind: 'approve' (book the loan and send the approval
    notice) or 'deny' (send the adverse action notice)."""
    snap = app.current_snapshot
    snapshot_hash = snap.hash if snap else None
    if kind == "approve":
        notice = approval_notice(app)
        actions = [
            {"action": "book_loan", "target": "core_banking",
             "payload": loan_payload(app, snapshot_hash)},
            {"action": "send_notice", "target": "notice_service",
             "payload": {"application_id": app.id, "notice_type": "approval", "text": notice}},
        ]
        summary = (f"Book loan of ${app.loan_amount:,.0f} in core banking and send the "
                   f"approval notice to {app.applicant.full_name}")
    else:
        codes = list(reason_codes or [])
        notice = adverse_notice(app, codes)
        actions = [{"action": "send_notice", "target": "notice_service",
                    "payload": {"application_id": app.id, "notice_type": "adverse_action",
                                "reason_codes": codes[:4], "text": notice}}]
        summary = f"Send the adverse action notice to {app.applicant.full_name}"
    content = {"actions": actions, "snapshot_hash": snapshot_hash}
    return {"kind": kind, "summary": summary, "actions": actions, "notice_text": notice,
            "snapshot_hash": snapshot_hash,
            "content_hash": hashlib.sha256(canonical(content).encode()).hexdigest()}


def idempotency_key(app: Application, action: str, content_hash: str) -> str:
    """Stable per case, action and content version: the same approval twice gives the same key."""
    return f"app{app.id}:{action}:{content_hash[:20]}"


def _approve(s: Session, app: Application, prop: dict, officer: str, role: str) -> list[Approval]:
    expires = utcnow() + settings.duration("APPROVAL_EXPIRY")
    rows = []
    for a in prop["actions"]:
        row = Approval(application_id=app.id, action=a["action"], target=a["target"],
                       content_hash=prop["content_hash"], decided_by=officer, role=role,
                       decision="approved", expires_at=expires)
        s.add(row)
        rows.append(row)
    s.flush()
    log(s, "approval", f"human:{officer}", f"approved: {prop['summary']}", app.id, role=role,
        content_hash=prop["content_hash"], expires_at=expires.isoformat(),
        actions=[a["action"] for a in prop["actions"]])
    return rows


def _queue(s: Session, app: Application, prop: dict, approvals: list[Approval]) -> list[OutboxAction]:
    """Outbox rows for the approved actions. A key that already exists means this exact content
    was queued before (a duplicate approval event): nothing new is queued."""
    from sqlalchemy import select
    queued = []
    by_action = {a.action: a for a in approvals}
    for a in prop["actions"]:
        key = idempotency_key(app, a["action"], prop["content_hash"])
        if s.scalars(select(OutboxAction).where(OutboxAction.idempotency_key == key)).first():
            continue
        row = OutboxAction(idempotency_key=key, application_id=app.id, action=a["action"],
                           target=a["target"], payload=a["payload"],
                           content_hash=prop["content_hash"],
                           approval_id=by_action[a["action"]].approval_id, status="pending",
                           next_attempt_at=utcnow())
        s.add(row)
        queued.append(row)
    s.flush()
    log(s, "outbox", "code", "actions queued", app.id,
        actions=[{"action": q.action, "idempotency_key": q.idempotency_key} for q in queued])
    return queued


def official_recommendation(app: Application) -> Optional[str]:
    rec = app.current_recommendation
    return rec.recommendation if rec else None


def disagrees(app: Application, decision: str) -> bool:
    """The officer's decision differs from the official recommendation (refer agrees with
    either, since it leaves the decision to the officer)."""
    rec = official_recommendation(app)
    return (rec == "approve" and decision == "deny") or (rec == "deny" and decision == "approve")


class DecisionRefused(Exception):
    """The decision event can't be applied (stale content, wrong role, missing reasons)."""


def apply_decision(s: Session, app: Application, payload: dict) -> str:
    """Apply a reviewer's decision event. Returns a short description of what happened."""
    decision, officer, role = payload["decision"], payload["officer"], payload["role"]
    codes = list(payload.get("reason_codes") or [])
    notes = payload.get("notes")
    if role not in ROLES or not officer:
        raise DecisionRefused("a name and a role are required")
    if decision == "deny" and not codes:
        raise DecisionRefused("a denial needs at least one reason code")
    if app.status in ("escalated", "awaiting_second_approval") and role not in SENIOR:
        raise DecisionRefused(f"a case that is {app.status} needs a senior officer")

    kind = "approve" if decision == "approve" else "deny"
    prop = proposal(app, kind, codes) if decision != "request_info" else None
    if prop and payload.get("content_hash") and payload["content_hash"] != prop["content_hash"]:
        raise DecisionRefused("the case changed after it was shown (content hash mismatch); "
                              "review it again")
    actor = f"human:{officer}"
    s.add(OfficerReview(application_id=app.id, officer_name=officer, role=role,
                        decision={"approve": "approved", "deny": "denied",
                                  "request_info": "request_info"}[decision],
                        reason_codes=codes, notes=notes))
    log(s, "officer_review", actor, f"decision: {decision}", app.id, role=role,
        reason_codes=codes, notes=notes, system_recommendation=official_recommendation(app),
        content_hash=prop["content_hash"] if prop else None)

    if decision == "request_info":
        transition(s, app, "request_info", actor)
        return "asked the applicant for more information"

    senior = role in SENIOR
    if not senior and disagrees(app, decision):
        if decision == "approve":   # kept, so the senior officer's approval is the second one
            _approve(s, app, prop, officer, role)
        transition(s, app, "officer_disagrees", actor, officer_decision=decision,
                   recommendation=official_recommendation(app))
        return "escalated: the decision differs from the official recommendation"

    if decision == "deny":
        transition(s, app, "senior_deny" if senior and app.status != "in_review"
                   else "officer_deny", actor)
        return "denied; the adverse action notice now needs its own approval"

    # approve. Above SECOND_APPROVAL_ABOVE a booking needs approvals from two different users, one
    # of them a senior officer or an administrator; the first approval waits for the second.
    # Who approved, and whether they are two different users with the right roles, is checked by
    # the worker against the users table before anything is sent (Control 2), not here.
    earlier = [a for a in app.approvals if a.content_hash == prop["content_hash"] and a.decision == "approved"
               and a.invalidated_at is None]
    if needs_second_approval(app) and app.status in ("in_review", "escalated") and not earlier:
        _approve(s, app, prop, officer, role)
        transition(s, app, "officer_approve_needs_second" if app.status == "in_review"
                   else "senior_approve_needs_second", actor, limit=settings.number("SECOND_APPROVAL_ABOVE"))
        return "approved; waiting for a second approval by a different senior officer or administrator"
    approvals = _approve(s, app, prop, officer, role)
    # A senior officer's approval counts as the second approval, and decides escalated cases.
    transition(s, app, "senior_approve" if senior else "officer_approve", actor)
    _queue(s, app, prop, approvals)
    transition(s, app, "actions_queued")
    return ("second approval given; actions queued" if senior and len(
        [a for a in app.approvals if a.content_hash == prop["content_hash"]
         and a.role == "loan_officer"]) else "approved; actions queued")


def apply_notice_approval(s: Session, app: Application, payload: dict) -> str:
    """After a denial, the adverse action notice gets its own approval, then is queued."""
    officer, role = payload["officer"], payload["role"]
    review = max((r for r in app.officer_reviews if r.decision == "denied"),
                 key=lambda r: r.id, default=None)
    if review is None:
        raise DecisionRefused("no denial on record for this case")
    prop = proposal(app, "deny", review.reason_codes)
    if payload.get("content_hash") and payload["content_hash"] != prop["content_hash"]:
        raise DecisionRefused("the notice changed after it was shown (content hash mismatch)")
    approvals = _approve(s, app, prop, officer, role)
    transition(s, app, "notice_approved", f"human:{officer}")
    _queue(s, app, prop, approvals)
    return "adverse action notice approved and queued"


def approval_problems(s: Session, action: OutboxAction, now: Optional[datetime] = None) -> list[str]:
    """Rule 17, checked again at execution time: every approval behind this action must exist,
    be approved, unexpired, not invalidated, and match the action's content hash, which must
    still match what the case would propose now."""
    from sqlalchemy import select
    now = now or utcnow()
    app = s.get(Application, action.application_id)
    rows = s.scalars(select(Approval).where(Approval.application_id == app.id,
                                            Approval.action == action.action,
                                            Approval.content_hash == action.content_hash)).all()
    problems = []
    if not rows:
        problems.append("no approval on record")
    for a in rows:
        if a.decision != "approved":
            problems.append(f"approval {a.approval_id[:8]} was rejected")
        if a.invalidated_at is not None:
            problems.append(f"approval {a.approval_id[:8]} was invalidated ({a.invalid_reason})")
        if a.expired_at is not None or now >= a.expires_at:
            problems.append(f"approval {a.approval_id[:8]} expired at {a.expires_at:%Y-%m-%d %H:%M} UTC")
        if a.used_at is not None and a.approval_id != action.approval_id:
            problems.append(f"approval {a.approval_id[:8]} was already used")
    if needs_second_approval(app) and action.action == "book_loan" and \
            not any(a.role in SENIOR and a.decision == "approved" for a in rows):
        problems.append("a senior officer's approval is required above the amount limit")
    # The content must still be what the case proposes now (a re-run changes the snapshot).
    kind = "approve" if action.payload.get("notice_type") != "adverse_action" else "deny"
    codes = action.payload.get("reason_codes")
    current = proposal(app, kind, codes)["content_hash"]
    if current != action.content_hash:
        problems.append("the content changed since approval (content hash mismatch)")
    return problems


def authorization_problems(s: Session, action: OutboxAction) -> list[str]:
    """Control 2 (rule 28), checked by the worker before an action is sent and before a retry:
    every approval behind the action must come from a user who exists in `users`, is active and
    has a role that may approve (its role read from `users`, never the role stored on the
    approval); a viewer never approves; a booking above SECOND_APPROVAL_ABOVE needs approvals
    from two different users, at least one of them senior_officer or admin, and one user's
    approvals never count twice, whatever their role. An empty list means authorized."""
    from sqlalchemy import select
    from loan_system import auth
    app = s.get(Application, action.application_id)
    rows = [a for a in s.scalars(select(Approval).where(
        Approval.application_id == app.id, Approval.action == action.action,
        Approval.content_hash == action.content_hash)).all() if a.decision == "approved"]
    problems, valid = [], {}
    for a in rows:
        u = auth.get(s, a.decided_by)
        if u is None:
            problems.append(f"approver {a.decided_by!r} is not a user")
        elif not u.active:
            problems.append(f"approver {u.username} is deactivated; their approval is void")
        elif u.role == "viewer":
            problems.append(f"approver {u.username} is a viewer and can't approve")
        elif u.role not in auth.APPROVER_ROLES:
            problems.append(f"approver {u.username} has the role {u.role}, which can't approve")
        else:
            if a.role != u.role:
                problems.append(f"approval {a.approval_id[:8]} claims the role {a.role}, but "
                                f"{u.username} is {u.role}")
            valid[u.username] = u.role
    if not rows:
        problems.append("no approval on record")
    if action.action == "book_loan" and needs_second_approval(app):
        if len(valid) < 2:
            problems.append(f"a booking above {settings.number('SECOND_APPROVAL_ABOVE'):,.0f} needs "
                            f"approvals from two different users ({len(valid)} valid)")
        if not any(r in auth.SENIOR_ROLES for r in valid.values()):
            problems.append("a booking above the limit needs a senior officer's or an admin's approval")
    return problems


def conflicts(app: Application) -> list[str]:
    """Conflicts the reviewer should see (D3)."""
    out = []
    review = max(app.officer_reviews, key=lambda r: r.id, default=None)
    rec = official_recommendation(app)
    if review is not None and rec and app.status == "escalated":
        d = {"approved": "approve", "denied": "deny"}.get(review.decision)
        if d and disagrees(app, d):
            out.append(f"Recommendation vs officer: the system recommended {rec}, "
                       f"{review.officer_name} decided {d}.")
    codes = {f.code for f in app.current_flags}
    if "INCOME_MISMATCH" in codes or any(f.source in ("pattern", "consistency")
                                         for f in app.current_flags):
        out.append("Documents inconsistent: " + ", ".join(
            sorted(f.code for f in app.current_flags
                   if f.code == "INCOME_MISMATCH" or f.source in ("pattern", "consistency"))))
    if any(a.expired_at is not None for a in app.approvals):
        out.append("An earlier approval expired before it was executed.")
    return out

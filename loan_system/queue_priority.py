"""The one review queue and its order.

Rule tiers first, set by code: 1 "Act now" (failed external actions, approvals expiring within
DUE_SOON_HOURS, overdue cases), 2 "Escalated", 3 "Review". Within a tier, Kev's stored priority
scores order the cases when every case in the tier has one for its current snapshot; otherwise
the rules order them (critical flags first, then time waiting). The order is computed when shown,
never stored, and reading the queue never calls Kev.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import Application, Approval, KevJudgment, utcnow

WAITING_STATES = ("in_review", "escalated", "awaiting_second_approval", "expired", "denied",
                  "failed")
TIERS = {1: "Act now", 2: "Escalated", 3: "Review"}
SENIOR_STATES = ("escalated", "awaiting_second_approval", "failed")
# Approved but not executed yet: in the queue only while an approval is about to expire.
EXECUTING_STATES = ("approved", "actions_pending")


@dataclass
class QueueItem:
    app: Application
    tier: int
    tier_reason: str
    action_needed: str
    role: str
    waiting: timedelta
    due_in: Optional[timedelta]
    critical: int
    scores: dict[str, float] = field(default_factory=dict)
    order_key: tuple = ()

    @property
    def priority_score(self) -> Optional[float]:
        return max(self.scores.values()) if self.scores else None


def _waiting_since(app: Application) -> datetime:
    return app.status_changed_at or app.created_at


def action_needed(app: Application) -> tuple[str, str]:
    """(what a person must do, which role does it)."""
    if app.status in EXECUTING_STATES:
        return "Approval expires soon and hasn't executed: check sending (paused?)", "loan_officer"
    if app.status == "failed":
        if any(o.status == "failed" for o in app.outbox):
            return "Retry or resolve a failed external action", "senior_officer"
        return "Investigate a failed run", "senior_officer"
    if app.status == "escalated":
        return "Senior decision on an escalated case", "senior_officer"
    if app.status == "awaiting_second_approval":
        return "Second approval (loan above the limit)", "senior_officer"
    if app.status == "denied":
        return "Approve the adverse action notice", "loan_officer"
    if app.status == "expired":
        return "Review again: the approval expired", "loan_officer"
    return "Review the recommendation", "loan_officer"


def kev_scores(session: Session, app: Application) -> dict[str, float]:
    """The stored priority scores for the case's current snapshot (never calls Kev)."""
    snap = app.current_snapshot
    if snap is None:
        return {}
    rows = session.scalars(select(KevJudgment).where(
        KevJudgment.application_id == app.id, KevJudgment.snapshot_hash == snap.hash,
        KevJudgment.purpose == "priority")).all()
    out = {}
    for r in sorted(rows, key=lambda r: r.id):
        if r.score is not None:
            out[r.keyword] = r.score
    return out


def build(session: Session, now: Optional[datetime] = None) -> tuple[list[QueueItem], str]:
    """The ordered queue and how it was ordered ("ordered by Kev" or "ordered by rules")."""
    now = now or utcnow()
    deadline = settings.duration("REVIEW_DEADLINE")
    due_soon = settings.duration("DUE_SOON")
    apps = session.scalars(select(Application).where(
        Application.status.in_(WAITING_STATES + EXECUTING_STATES))).all()
    items = []
    for app in apps:
        if app.status == "denied" and any(o.content_hash for o in app.outbox
                                          if o.payload.get("notice_type") == "adverse_action"):
            continue  # the notice was already approved
        since = _waiting_since(app)
        waiting = now - since
        due_in = deadline - waiting if app.status in ("in_review", "awaiting_second_approval",
                                                     "expired", "denied") else None
        expiring = [a for a in app.approvals if a.decision == "approved" and a.used_at is None
                    and a.expired_at is None and a.invalidated_at is None
                    and a.expires_at - now <= due_soon]
        failed_action = any(o.status == "failed" for o in app.outbox)
        if app.status in EXECUTING_STATES and not expiring:
            continue  # the worker is carrying it out; nothing for a person yet
        if failed_action:
            tier, why = 1, "a failed external action"
        elif expiring:
            tier, why = 1, "an approval expires within " + f"{settings.number('DUE_SOON_HOURS'):g} h"
            due_in = min(a.expires_at for a in expiring) - now
        elif due_in is not None and due_in <= timedelta(0):
            tier, why = 1, "past the review deadline"
        elif app.status in ("escalated", "awaiting_second_approval", "failed"):
            tier, why = 2, "escalated to a senior officer"
        else:
            tier, why = 3, "waiting for review"
        action, role = action_needed(app)
        critical = sum(f.severity == "critical" for f in app.current_flags)
        items.append(QueueItem(app, tier, why, action, role, waiting, due_in, critical,
                               kev_scores(session, app)))
    by_kev = bool(items) and all(i.scores for i in items)
    for i in items:
        # Aging: each full review deadline of waiting adds one to the priority, so no case waits
        # forever behind newer, higher-scored ones (overdue cases are tier 1 anyway).
        aging = i.waiting / deadline if deadline.total_seconds() else 0
        if by_kev:
            i.order_key = (i.tier, -((i.priority_score or 0) + aging), -i.waiting.total_seconds())
        else:
            i.order_key = (i.tier, -i.critical, -i.waiting.total_seconds())
    items.sort(key=lambda i: i.order_key)
    return items, "ordered by Kev" if by_kev else "ordered by rules"


def score_case(session: Session, app: Application) -> Optional[dict]:
    """H5: ask Kev for the case's priority scores once per snapshot (conflict, delay_risk), when
    it enters the queue. Reuses Mode B's consistency scores for `conflict` when they exist for
    the same snapshot. Kev unavailable: logged, and the queue falls back to rule order."""
    from loan_system import kev
    from loan_system.db import log
    from loan_system.snapshot import case_summary
    snap = app.current_snapshot
    if snap is None or app.status not in WAITING_STATES:
        return None
    if kev_scores(session, app):
        return None  # already scored for this snapshot
    decided = kev.stored(session, app.id, snap.hash, purpose="decision")
    questions = {"delay_risk": {"type": "noul", "instructions":
                                "Would delaying the review of this case risk an error?"}}
    reused = None
    if "consistent_income" in decided and "consistent_employment" in decided:
        reused = round(1 - min(decided["consistent_income"], decided["consistent_employment"]), 4)
    else:
        questions["conflict"] = {"type": "noul", "instructions":
                                 "Is the evidence in this case conflicting?"}
    try:
        kev.ask(session, application_id=app.id, snapshot_hash=snap.hash, purpose="priority",
                state={"case": case_summary(snap.data)}, questions=questions,
                step="queue_priority")
    except kev.KevUnavailable as exc:
        log(session, "queue_priority", "code", "priority not scored: Kev unavailable", app.id,
            error=str(exc))
        return None
    if reused is not None:
        session.add(KevJudgment(application_id=app.id, snapshot_hash=snap.hash,
                                purpose="priority", keyword="conflict",
                                question="Is the evidence in this case conflicting?",
                                scores={"reused_from": ["consistent_income",
                                                        "consistent_employment"]},
                                score=reused, duration_seconds=0))
        log(session, "queue_priority", "code", "conflict reused from Mode B", app.id,
            conflict=reused, snapshot_hash=snap.hash)
    session.flush()
    return kev_scores(session, app)

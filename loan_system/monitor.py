"""The Operations monitor: work waiting for a person, counted by code.

Rows are the kinds of work; columns are counts and times. Cell colors show importance from fixed
thresholds (not size), and every colored cell also carries a text marker.
"""
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import queue_priority
from loan_system import settings
from loan_system.db import Application, Approval, AuditLog, Event, OfficerReview, OutboxAction, utcnow

KINDS = ["Review recommendation", "Confirm extracted field", "Senior approval",
         "Approval expiring", "Failed external action"]
COLUMNS = ["Open", "Overdue", "Due soon", "Oldest waiting (h)", "Median waiting (h)",
           "Done today", "Failed", "Needs attention"]


@dataclass
class Item:
    kind: str
    application_id: int
    waiting: timedelta
    due_in: Optional[timedelta]
    detail: str


def _since(app: Application) -> datetime:
    return app.status_changed_at or app.created_at


def open_items(s: Session, now: Optional[datetime] = None) -> list[Item]:
    now = now or utcnow()
    deadline = settings.duration("REVIEW_DEADLINE")
    items: list[Item] = []
    apps = s.scalars(select(Application).where(Application.status.in_(
        ("in_review", "expired", "denied", "escalated", "awaiting_second_approval")))).all()
    for app in apps:
        waiting = now - _since(app)
        due = deadline - waiting
        if app.status == "denied":
            if any(o.payload.get("notice_type") == "adverse_action" for o in app.outbox):
                continue
            items.append(Item(KINDS[0], app.id, waiting, due, "approve the adverse action notice"))
        elif app.status in ("in_review", "expired"):
            items.append(Item(KINDS[0], app.id, waiting, due, app.status))
        else:
            items.append(Item(KINDS[2], app.id, waiting, due, app.status))
        pending_fields = [f for d in app.documents for f in d.latest_fields().values()
                          if f.needs_review and not f.verified_by_human and f.method != "code"]
        if pending_fields and app.status != "denied":
            items.append(Item(KINDS[1], app.id, waiting, due,
                              f"{len(pending_fields)} field(s): "
                              + ", ".join(f.field_name for f in pending_fields[:3])))
    groups: dict[tuple, list[Approval]] = {}
    for a in s.scalars(select(Approval).where(
            Approval.decision == "approved", Approval.used_at.is_(None),
            Approval.expired_at.is_(None), Approval.invalidated_at.is_(None))).all():
        groups.setdefault((a.application_id, a.content_hash), []).append(a)
    for (app_id, _), rows in groups.items():
        first = min(rows, key=lambda a: a.created_at)
        items.append(Item(KINDS[3], app_id, now - first.created_at, first.expires_at - now,
                          f"{len(rows)} approved action(s) not executed yet"))
    for o in s.scalars(select(OutboxAction).where(OutboxAction.status == "failed")).all():
        items.append(Item(KINDS[4], o.application_id, now - o.updated_at, None,
                          f"{o.action} failed after {o.attempts} attempts: {o.last_error or ''}"[:120]))
    return items


def done_and_failed_today(s: Session, now: Optional[datetime] = None) -> dict[str, tuple[int, int]]:
    now = now or utcnow()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    reviews = s.scalars(select(OfficerReview).where(OfficerReview.decided_at >= start)).all()
    audits = s.scalars(select(AuditLog).where(AuditLog.created_at >= start)).all()
    evs = s.scalars(select(Event).where(Event.received_at >= start)).all()
    approvals = s.scalars(select(Approval).where(Approval.created_at >= start)).all()
    expired = s.scalars(select(Approval).where(Approval.expired_at >= start)).all()
    used = s.scalars(select(Approval).where(Approval.used_at >= start)).all()
    rejected_decisions = [e for e in evs if e.type in ("review_decision", "notice_approval")
                          and e.status == "rejected"]
    return {
        KINDS[0]: (sum(r.role != "senior_officer" for r in reviews)
                   + sum(1 for e in evs if e.type == "notice_approval" and e.status == "done"),
                   sum(e.payload.get("role") != "senior_officer" for e in rejected_decisions)),
        KINDS[1]: (sum(a.step == "field_verification" for a in audits), 0),
        KINDS[2]: (sum(r.role == "senior_officer" for r in reviews),
                   sum(e.payload.get("role") == "senior_officer" for e in rejected_decisions)),
        KINDS[3]: (len({(a.application_id, a.content_hash) for a in used}),
                   len({(a.application_id, a.content_hash) for a in expired})),
        KINDS[4]: (sum(1 for e in evs if e.type == "retry_action" and e.status == "done"), 0),
    }


def _hours(td: timedelta) -> float:
    return round(td.total_seconds() / 3600, 2)


def table(s: Session, now: Optional[datetime] = None):
    """Monitor rows: {kind: {column: value}} plus the items behind them."""
    now = now or utcnow()
    due_soon = settings.duration("DUE_SOON")
    threshold = settings.number("KEV_ATTENTION_THRESHOLD")
    items = open_items(s, now)
    done = done_and_failed_today(s, now)
    queue, _ = queue_priority.build(s, now)
    scores = {q.app.id: q.priority_score for q in queue}
    rows = {}
    for kind in KINDS + ["Total"]:
        its = items if kind == "Total" else [i for i in items if i.kind == kind]
        waits = [i.waiting for i in its]
        d, f = (sum(v[0] for v in done.values()), sum(v[1] for v in done.values())) \
            if kind == "Total" else done[kind]
        if kind == KINDS[4]:
            f = len(its)  # open failed actions are failures still waiting
        elif kind == "Total":
            f += len([i for i in items if i.kind == KINDS[4]])
        rows[kind] = {
            "Open": len(its),
            "Overdue": sum(1 for i in its if i.due_in is not None and i.due_in < timedelta(0)),
            "Due soon": sum(1 for i in its if i.due_in is not None
                            and timedelta(0) <= i.due_in < due_soon),
            "Oldest waiting (h)": _hours(max(waits)) if waits else 0.0,
            "Median waiting (h)": _hours(statistics.median(waits)) if waits else 0.0,
            "Done today": d,
            "Failed": f,
            "Needs attention": len({i.application_id for i in its
                                    if (scores.get(i.application_id) or 0) >= threshold}),
        }
    return rows, items


def cell_level(column: str, value: float) -> Optional[str]:
    """'red', 'amber' or None, from fixed thresholds in code."""
    deadline_h = settings.duration("REVIEW_DEADLINE").total_seconds() / 3600
    if column == "Overdue" and value > 0:
        return "red"
    if column == "Due soon" and value > 0:
        return "amber"
    if column == "Oldest waiting (h)":
        if value >= deadline_h:
            return "red"
        if value >= settings.number("WAITING_WARN_SHARE") * deadline_h:
            return "amber"
    if column == "Failed" and value > 0:
        return "red"
    if column == "Needs attention" and value > 0:
        return "amber"
    return None  # Open, Median waiting and Done today stay neutral


def matching(items: list[Item], kind: Optional[str], column: Optional[str]) -> list[Item]:
    """The items a row or a cell counts."""
    due_soon = settings.duration("DUE_SOON")
    its = items if kind in (None, "Total") else [i for i in items if i.kind == kind]
    if column == "Overdue":
        its = [i for i in its if i.due_in is not None and i.due_in < timedelta(0)]
    elif column == "Due soon":
        its = [i for i in its if i.due_in is not None and timedelta(0) <= i.due_in < due_soon]
    elif column == "Failed":
        its = [i for i in its if i.kind == KINDS[4]]
    return its


MIN_GROUP = 100  # gender and age appear only as aggregates over groups of at least this size


def waiting_by_group(s: Session, now: Optional[datetime] = None) -> dict[str, list[dict]]:
    """Fairness of waiting (H5): median hours from entering the review queue to the first
    officer decision (or until now, if still waiting), by applicant gender and age band. Groups
    under MIN_GROUP cases are counted but their median is not shown. These attributes are never
    given to Kev or the risk model; they are read here only for this aggregate."""
    now = now or utcnow()
    waits: list[tuple[Optional[str], Optional[int], float]] = []
    for app in s.scalars(select(Application)).all():
        entered = [a.created_at for a in app.audit_logs if a.step == "state"
                   and (a.details or {}).get("state_to") in ("in_review", "escalated")]
        if not entered:
            continue
        start = min(entered)
        decided = [r.decided_at for r in app.officer_reviews if r.decided_at]
        end = min(decided) if decided else now
        waits.append((app.applicant.gender, app.applicant.age, (end - start).total_seconds() / 3600))

    def band(age):
        if age is None:
            return "not recorded"
        return "<25" if age < 25 else "25-34" if age < 35 else "35-49" if age < 50 else "50+"

    out = {}
    for name, key in (("gender", lambda w: w[0] or "not recorded"), ("age band", lambda w: band(w[1]))):
        groups: dict[str, list[float]] = {}
        for w in waits:
            groups.setdefault(key(w), []).append(w[2])
        out[name] = [{"group": g, "cases": len(v),
                      "median_wait_h": round(statistics.median(v), 2) if len(v) >= MIN_GROUP else None}
                     for g, v in sorted(groups.items())]
    return out

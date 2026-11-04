"""The input snapshot: the shared facts of one run, hashed.

Built after the EBM score. Both decision modes read only this (rule 20), every recommendation
stores its hash, and an approval is bound to it: a re-run that changes any fact changes the hash
and invalidates earlier approvals.
"""
import hashlib
import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from calculations import RULES
from db import Application, Snapshot, log


def canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def digest(data: Any) -> str:
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def facts(session: Session, app: Application, scorer=None) -> dict[str, Any]:
    """Everything the decision modes may use, read from the current evaluation."""
    from coordinator import documented_income, stored_form

    form = stored_form(session, app)
    score = app.current_risk_score
    contributions = dict(score.contributions) if score else {}
    ranked = sorted(contributions.items(), key=lambda kv: kv[1], reverse=True)
    baseline = None
    if score is not None and scorer is not None:
        if scorer.model_version == score.model_version:
            baseline = scorer.baseline_log_odds
        else:
            old = scorer.model_path.parent / f"{score.model_version}.pkl"
            if old.exists():
                from risk_scorer import RiskScorer
                baseline = RiskScorer(old, check_features=False).baseline_log_odds
    documents = {}
    for d in sorted(app.documents, key=lambda d: d.id):
        documents[d.doc_type] = {
            name: {"value": f.field_value, "page": f.source_page, "method": f.method,
                   "needs_review": bool(f.needs_review), "verified_by_human": bool(f.verified_by_human)}
            for name, f in d.latest_fields().items()}
    return {
        "application_id": app.id,
        "applicant": {"applicant_id": app.applicant_id, "name": app.applicant.full_name},
        "loan": {"amount": app.loan_amount, "intent": app.loan_intent,
                 "interest_rate": app.interest_rate, "term_months": app.term_months},
        "form": {k: v for k, v in form.items() if k != "full_name"},
        "documented_income": documented_income(app),
        "documents": documents,
        "calculations": [{"metric": c.metric, "value": c.value, "assumptions": c.assumptions}
                         for c in app.current_calculations],
        "flags": [{"code": f.code, "source": f.source, "severity": f.severity,
                   "evidence": f.evidence} for f in app.current_flags],
        "risk": None if score is None else {
            "model_version": score.model_version,
            "default_probability": score.default_probability,
            "baseline_log_odds": baseline,
            "contributions": contributions,
            "top_risk_drivers": [[k, v] for k, v in ranked if v > 0][:3],
            "top_protective_factors": [[k, v] for k, v in reversed(ranked) if v < 0][:3],
        },
        "rule_limits": dict(RULES),
    }


def build(session: Session, app: Application, scorer=None) -> Snapshot:
    """Store the snapshot of the current evaluation (the caller commits)."""
    data = facts(session, app, scorer)
    snap = Snapshot(application_id=app.id, data=data, hash=digest(data))
    session.add(snap)
    log(session, "snapshot", "code", "input snapshot built", app.id, snapshot_hash=snap.hash,
        flags=len(data["flags"]), calculations=len(data["calculations"]))
    return snap


def current_hash(app: Application) -> Optional[str]:
    snap = app.current_snapshot
    return snap.hash if snap else None

"""Live operating figures for the Operations page, read only from audit_log (plain code).

- Review time: from an "opened case" row on page 4 to that case's next officer decision
  (`officer_review` "decision: …"), per decision; reviews over REVIEW_TIME_MAX_MINUTES (60) are
  ignored (a case left open, not a review). Officer cost = review minutes × wage / 60.
- Chat cost this month: the assistant's LLM calls this calendar month (UTC), their logged input
  and output tokens, priced with the lowest and highest OpenRouter provider price for the same
  model (eval/prices/prices_<date>.json, with its URL and date).
"""
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system.db import AuditLog, utcnow

ROOT = Path(__file__).resolve().parent.parent
REVIEW_TIME_MAX_MINUTES = 60


def prices() -> dict:
    """The latest price file: OpenRouter provider prices and the BLS loan officer wage."""
    files = sorted((ROOT / "eval" / "prices").glob("prices_*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else {}


def review_times(session: Session) -> list[float]:
    """Minutes from opening a case to the decision, one per decision (over 60 minutes ignored)."""
    rows = session.execute(select(AuditLog.application_id, AuditLog.step, AuditLog.action,
                                  AuditLog.created_at)
                           .where(AuditLog.application_id.is_not(None),
                                  ((AuditLog.step == "review") & (AuditLog.action == "opened case"))
                                  | ((AuditLog.step == "officer_review")
                                     & AuditLog.action.like("decision:%")))
                           .order_by(AuditLog.id)).all()
    opened: dict[int, datetime] = {}
    minutes = []
    for app_id, step, _action, at in rows:
        if step == "review":
            opened[app_id] = at  # the latest opening before the decision counts
        elif app_id in opened:
            m = (at - opened.pop(app_id)).total_seconds() / 60
            if 0 <= m <= REVIEW_TIME_MAX_MINUTES:
                minutes.append(m)
    return minutes


def review_cost(session: Session) -> dict:
    minutes = review_times(session)
    wage = prices().get("wage") or {}
    hourly = wage.get("median_hourly")
    med: Optional[float] = statistics.median(minutes) if minutes else None
    return {"reviews": len(minutes), "median_minutes": med,
            "cost_per_case": None if med is None or hourly is None else med * hourly / 60,
            "wage": hourly, "wage_source": wage.get("source"), "wage_as_of": wage.get("as_of")}


def chat_cost_this_month(session: Session, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    rows = session.scalars(select(AuditLog).where(
        AuditLog.step == "assistant", AuditLog.actor == "model",
        AuditLog.action.like("llm call%"), AuditLog.created_at >= start)).all()
    table = prices().get("models") or {}
    out = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "low": 0.0, "high": 0.0,
           "unpriced_calls": 0, "month": f"{now:%Y-%m}", "looked_up": prices().get("looked_up")}
    for r in rows:
        d = r.details or {}
        tin = d.get("input_tokens") or d.get("prompt_tokens") or 0
        tout = d.get("output_tokens") or 0
        out["calls"] += 1
        out["input_tokens"] += tin
        out["output_tokens"] += tout
        providers = (table.get(d.get("model") or "") or {}).get("providers")
        if not providers:
            out["unpriced_calls"] += 1  # a model with no OpenRouter listing
            continue
        costs = [(tin * p["input"] + tout * p["output"]) / 1e6 for p in providers]
        out["low"] += min(costs)
        out["high"] += max(costs)
    return out

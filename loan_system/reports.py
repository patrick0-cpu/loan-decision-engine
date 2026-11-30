"""The review tool: a review of the whole system's progress, saved as an HTML file.

`create_review(period)` with period `today` (since 00:00 UTC), `week` (the last 7 days), `month`
(the last 30 days) or `all`. Code computes every fact (rule 26) from the database: applications
by status, median processing and review times, escalations, approvals executed and expired,
outbox failures and retries, Kev's recommendations and how often officers agreed, events waiting,
model cost (logged tokens x the OpenRouter prices in eval/prices/) and officer cost (the 10-minute
review estimate of docs/production.md at the BLS wage). Gender and age appear only in groups of at
least 100. The chat model writes only the text around the facts table; the number check applies
to that text (a number not in the facts gets one retry, then the text is marked). The file goes
to reports/review_<timestamp>.html (git-ignored), with an audit_log row.
"""
import html
import json
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from loan_system import guard
from loan_system import llm
from loan_system import operating_cost
from loan_system.db import PROJECT_ROOT, Application, AuditLog, log, utcnow
from loan_system.validation import unsupported_numbers

PERIODS = ("today", "week", "month", "all")
REVIEW_MINUTES_ESTIMATE = 10   # docs/production.md: 10 minutes per case (low 5, high 20)
MIN_GROUP = 100


def reports_dir() -> Path:
    path = Path(os.getenv("REPORTS_DIR") or PROJECT_ROOT / "reports")
    return path if path.is_absolute() else PROJECT_ROOT / path


def since(period: str, now: Optional[datetime] = None) -> Optional[datetime]:
    now = now or utcnow()
    if period == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        return now - timedelta(days=7)
    if period == "month":
        return now - timedelta(days=30)
    return None


def _db_time(dt: Optional[datetime]) -> str:
    return "0001-01-01 00:00:00" if dt is None else dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ")


def _parse(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))


def facts(engine, period: str) -> dict[str, Any]:
    """Every number of the review, computed by code."""
    start = since(period)
    t0 = _db_time(start)
    with engine.connect() as c:
        q = lambda sql, **k: c.execute(text(sql), {"t0": t0, **k}).all()  # noqa: E731
        by_status = {s: n for s, n in q("SELECT status, COUNT(*) FROM applications WHERE created_at >= :t0 "
                                       "GROUP BY status ORDER BY status")}
        apps = sum(by_status.values())
        # processing: application created -> first gatekeeper row (recommendation ready)
        rows = q("SELECT a.id, a.created_at, MIN(l.created_at) FROM applications a JOIN audit_log l "
                 "ON l.application_id = a.id AND l.step = 'gatekeeper' WHERE a.created_at >= :t0 GROUP BY a.id")
        processing = [(_parse(g) - _parse(cr)).total_seconds() for _, cr, g in rows]
        escalations = q("SELECT COUNT(*) FROM audit_log WHERE step = 'state' AND action LIKE '%-> escalated' "
                        "AND created_at >= :t0")[0][0]
        executed = q("SELECT COUNT(*) FROM approvals WHERE used_at IS NOT NULL AND used_at >= :t0")[0][0]
        expired = q("SELECT COUNT(*) FROM approvals WHERE expired_at IS NOT NULL AND expired_at >= :t0")[0][0]
        failed = q("SELECT COUNT(*) FROM outbox WHERE status = 'failed' AND created_at >= :t0")[0][0]
        retries = q("SELECT COALESCE(SUM(CASE WHEN attempts > 1 THEN attempts - 1 ELSE 0 END), 0) "
                    "FROM outbox WHERE created_at >= :t0")[0][0]
        kev = {r: n for r, n in q("SELECT recommendation, COUNT(*) FROM recommendations WHERE mode = 'kev' "
                                  "AND (official IS NULL OR official = 1) AND created_at >= :t0 "
                                  "GROUP BY recommendation ORDER BY recommendation")}
        # officers' first decision on each case vs the official recommendation shown then
        decided = q("SELECT o.application_id, o.decision, "
                    "(SELECT r.recommendation FROM recommendations r WHERE r.application_id = o.application_id "
                    " AND (r.official IS NULL OR r.official = 1) AND r.created_at <= o.decided_at "
                    " ORDER BY r.id DESC LIMIT 1) FROM officer_reviews o WHERE o.decided_at >= :t0 "
                    "AND o.id = (SELECT MIN(id) FROM officer_reviews x WHERE x.application_id = o.application_id)")
        firm = [(d, r) for _, d, r in decided if r in ("approve", "deny") and d in ("approved", "denied")]
        agree = sum((d == "approved") == (r == "approve") for d, r in firm)
        refer_decided = sum(1 for _, d, r in decided if r == "refer")
        waiting = q("SELECT COUNT(*) FROM events WHERE status = 'pending'")[0][0]
        decisions = q("SELECT COUNT(*) FROM officer_reviews WHERE decided_at >= :t0")[0][0]
        calls = q("SELECT actor, details FROM audit_log WHERE created_at >= :t0 AND "
                  "((actor = 'model' AND action LIKE 'llm call%') OR (actor = 'kev' AND action = 'kev request'))")
        gender = q("SELECT p.gender, COUNT(*) FROM applications a JOIN applicants p ON p.id = a.applicant_id "
                   "WHERE a.created_at >= :t0 GROUP BY p.gender")
    with Session(engine) as s:
        review_min = [m for m in operating_cost.review_times(s)]  # all recorded reviews
    prices = operating_cost.prices()
    models = prices.get("models") or {}
    low = high = 0.0
    tokens_in = tokens_out = 0
    unpriced = 0
    for actor, details in calls:
        d = json.loads(details) if isinstance(details, str) else (details or {})
        tin, tout = d.get("input_tokens") or d.get("prompt_tokens") or 0, d.get("output_tokens") or 0
        tokens_in, tokens_out = tokens_in + tin, tokens_out + tout
        key = "kev-4b" if actor == "kev" else d.get("model")
        providers = (models.get(key) or {}).get("providers")
        if not providers:
            unpriced += 1
            continue
        costs = [(tin * p["input"] + tout * p["output"]) / 1e6 for p in providers]
        low, high = low + min(costs), high + max(costs)
    wage = (prices.get("wage") or {}).get("median_hourly")
    officer_cost = round(decisions * REVIEW_MINUTES_ESTIMATE * wage / 60, 2) if wage else None
    return {
        "period": period, "since": start.isoformat(timespec="seconds") if start else "the start",
        "applications": apps, "applications_by_status": by_status,
        "processing_median_seconds": round(statistics.median(processing), 1) if processing else None,
        "processing_measured": len(processing),
        "review_median_minutes": round(statistics.median(review_min), 2) if review_min else None,
        "reviews_measured": len(review_min),
        "escalations": escalations, "approvals_executed": executed, "approvals_expired": expired,
        "outbox_failed": failed, "outbox_retries": retries,
        "kev_recommendations": kev, "officer_decisions": decisions,
        "officer_agreed_with_kev": agree, "officer_firm_cases": len(firm), "refer_cases_decided": refer_decided,
        "officer_agreement_percent": round(100 * agree / len(firm), 1) if firm else None,
        "events_waiting": waiting,
        "model_calls": len(calls), "model_input_tokens": tokens_in, "model_output_tokens": tokens_out,
        "model_cost_low_usd": round(low, 6), "model_cost_high_usd": round(high, 6), "model_calls_unpriced": unpriced,
        "officer_cost_usd": officer_cost, "officer_minutes_per_case": REVIEW_MINUTES_ESTIMATE, "wage_per_hour": wage,
        "applications_by_gender": {g or "not recorded": n for g, n in gender if n >= MIN_GROUP},
        "gender_groups_hidden": sum(1 for _, n in gender if n < MIN_GROUP),
        "prices_looked_up": prices.get("looked_up"),
    }


def facts_rows(f: dict) -> list[tuple[str, str]]:
    """The facts table, label and value, all from code."""
    def v(x, unit=""):
        return "not available" if x is None else f"{x}{unit}"
    rows = [("Period", f"{f['period']} (since {f['since']})"), ("Applications", v(f["applications"]))]
    rows += [(f"  {s}", str(n)) for s, n in f["applications_by_status"].items()]
    rows += [("Median processing time (submitted to recommendation)",
              v(f["processing_median_seconds"], " s") + f" ({f['processing_measured']} applications)"),
             ("Median review time (opened to decision, all recorded reviews)",
              v(f["review_median_minutes"], " min") + f" ({f['reviews_measured']} reviews)"),
             ("Escalations", v(f["escalations"])), ("Approvals executed", v(f["approvals_executed"])),
             ("Approvals expired", v(f["approvals_expired"])), ("Outbox actions failed", v(f["outbox_failed"])),
             ("Outbox retries", v(f["outbox_retries"]))]
    rows += [(f"Kev recommended {r}", str(n)) for r, n in f["kev_recommendations"].items()]
    rows += [("Officer decisions", v(f["officer_decisions"])),
             ("Officers agreed with Kev (approve or deny cases)",
              f"{f['officer_agreed_with_kev']} of {f['officer_firm_cases']}"
              + (f" ({f['officer_agreement_percent']}%)" if f["officer_agreement_percent"] is not None else "")),
             ("Refer cases decided", v(f["refer_cases_decided"])), ("Events waiting now", v(f["events_waiting"])),
             ("Model calls (school server and Kev)", v(f["model_calls"])),
             ("Model tokens in / out", f"{f['model_input_tokens']} / {f['model_output_tokens']}"),
             ("Model cost at OpenRouter prices (USD)", f"{f['model_cost_low_usd']} to {f['model_cost_high_usd']}"),
             ("Officer cost (USD)", v(f["officer_cost_usd"]) + f" ({f['officer_minutes_per_case']} min per decision"
              + (f" at {f['wage_per_hour']} USD per hour)" if f["wage_per_hour"] else ")"))]
    if f["applications_by_gender"]:
        rows += [(f"Applications, gender {g}", str(n)) for g, n in f["applications_by_gender"].items()]
    if f["gender_groups_hidden"]:
        rows.append(("Gender groups under 100 (not shown)", str(f["gender_groups_hidden"])))
    return rows


SYSTEM = ("You write the short text of a progress review of a loan decision support system for its "
          "managers. You get a facts table computed by code. Write 3 short paragraphs: what happened "
          "in the period, what needs attention, and what the costs show. Use only numbers that are in "
          "the facts, written exactly as given (no new calculations, no percentages that are not in "
          "the facts). Never mention gender or age. Plain text, no headings, no tables.")


def create_review(engine, period: str, model: Optional[str] = None, session: Optional[Session] = None) -> dict:
    """Compute the facts, ask the chat model for the text around them, save the HTML file."""
    if period not in PERIODS:
        return {"error": f"period must be one of {', '.join(PERIODS)}"}
    f = facts(engine, period)
    model = model or llm.active_model()
    think = llm.capable(model, "thinking")
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": "Facts:\n" + json.dumps(guard.clean_tool_result(
                    {k: ("not available" if v is None else v) for k, v in f.items()}), indent=1, default=str)}]
    own = session is None
    s = session or Session(engine)
    narrative, unverified, error = "", [], None
    try:
        for attempt in (1, 2):
            try:
                r = llm.chat(messages, purpose="review text", step="review", model=model, think=think,
                             session=s, attempt=attempt)
            except llm.LLMError as exc:
                error = str(exc)
                break
            narrative = r.content.strip()
            unverified = unsupported_numbers(narrative, [f, facts_rows(f)])
            if not unverified:
                break
            messages += [{"role": "assistant", "content": narrative},
                         {"role": "user", "content": "These numbers are not in the facts: "
                          + ", ".join(unverified) + ". Rewrite the text using only numbers from the facts."}]
        stamp = utcnow().strftime("%Y%m%dT%H%M%S")
        out = reports_dir()
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"review_{period}_{stamp}.html"
        path.write_text(render(f, narrative, unverified, error, model), encoding="utf-8")
        log(s, "review", "model", "review created", None, period=period, file=path.name, model=model,
            unverified_numbers=unverified, error=error)
        if own:
            s.commit()
    finally:
        if own:
            s.close()
    return {"path": str(path), "file": path.name, "period": period, "facts": f,
            "unverified_numbers": unverified, "error": error, "model": model}


def render(f: dict, narrative: str, unverified: list, error: Optional[str], model: str) -> str:
    rows = "".join(f"<tr><td>{html.escape(a)}</td><td class='n'>{html.escape(b)}</td></tr>" for a, b in facts_rows(f))
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in narrative.split("\n\n") if p.strip()) or \
        f"<p><em>No text: {html.escape(error or 'the model gave no answer')}. The facts below are complete.</em></p>"
    warn = (f"<p class='warn'>Numbers in the text that are not in the facts: {html.escape(', '.join(unverified))}. "
            "Check them against the table.</p>") if unverified else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>System review ({html.escape(f['period'])})</title>
<style>body{{font-family:system-ui,Segoe UI,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1f2328}}
table{{border-collapse:collapse;width:100%}}td{{border-top:1px solid #ddd;padding:.3rem .5rem}}
td.n{{text-align:right;font-variant-numeric:tabular-nums}}.warn{{color:#a33a52}}.meta{{color:#666;font-size:.85rem}}</style>
</head><body><h1>System review: {html.escape(f['period'])}</h1>
<p class="meta">Created {utcnow():%Y-%m-%d %H:%M} UTC. Every number in the table is computed by code from the database;
the text is written by {html.escape(model)} from those numbers and checked against them. A review, not a decision.</p>
{paras}{warn}<h2>Facts</h2><table>{rows}</table>
<p class="meta">Model cost: logged tokens priced at the OpenRouter provider range (looked up {html.escape(str(f.get('prices_looked_up')))}),
not the school's cost (nothing per call). Officer cost: {f['officer_minutes_per_case']} minutes per decision, the estimate
in docs/production.md. Gender appears only for groups of at least {MIN_GROUP}.</p></body></html>"""

"""The input snapshot: the shared facts of one run, hashed.

Built after the EBM score. Both decision modes read only this (rule 20), every recommendation
stores its hash, and an approval is bound to it: a re-run that changes any fact changes the hash
and invalidates earlier approvals.
"""
import hashlib
import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from loan_system.calculations import RULES
from loan_system.db import Application, Snapshot, log


def canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def digest(data: Any) -> str:
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def facts(session: Session, app: Application, scorer=None) -> dict[str, Any]:
    """Everything the decision modes may use, read from the current evaluation."""
    from loan_system.coordinator import documented_income, stored_form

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
                from loan_system.risk_scorer import RiskScorer
                baseline = RiskScorer(old, check_features=False).baseline_log_odds
    from loan_system import guard
    removed = guard.removed_fields(app)   # fields the content guard keeps out of model inputs
    documents = {}
    for d in sorted(app.documents, key=lambda d: d.id):
        gone = removed.get(d.doc_type, set())
        documents[d.doc_type] = {
            name: {"value": _guarded(name, f.field_value, gone), "page": f.source_page, "method": f.method,
                   "needs_review": bool(f.needs_review), "verified_by_human": bool(f.verified_by_human)}
            for name, f in d.latest_fields().items()}
    return {
        "application_id": app.id,
        "applicant": {"applicant_id": app.applicant_id,
                      "name": guard.REMOVED if "full_name" in removed.get("form", set())
                      else guard.clean(app.applicant.full_name)},
        "loan": {"amount": app.loan_amount, "intent": app.loan_intent,
                 "interest_rate": app.interest_rate, "term_months": app.term_months},
        "form": {k: v for k, v in form.items() if k != "full_name"},
        "documented_income": documented_income(app),
        "documents": documents,
        "calculations": [{"metric": c.metric, "value": c.value, "assumptions": c.assumptions}
                         for c in app.current_calculations],
        "flags": [{"code": f.code, "source": f.source, "severity": f.severity,
                   "evidence": _flag_evidence(f)} for f in app.current_flags],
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


def _guarded(name: str, value, removed: set):
    """A document field as model inputs see it: free text the guard removed (or that fails its
    checks) is replaced; numbers, dates and periods are unchanged."""
    from loan_system import guard
    if not isinstance(value, str):
        return value
    if name == "transactions":
        try:
            rows = json.loads(value or "[]")
        except ValueError:
            return guard.REMOVED
        for i, r in enumerate(rows if isinstance(rows, list) else []):
            if isinstance(r, dict) and isinstance(r.get("description"), str):
                if f"transactions[{i}].description" in removed or guard.value_problems(r["description"]):
                    r["description"] = guard.REMOVED
        return json.dumps(rows)
    return guard.REMOVED if name in removed else guard.clean(value)


def _flag_evidence(f) -> dict:
    """Flag evidence for the snapshot. An UNTRUSTED_CONTENT flag keeps only the document, pages
    and kinds: its excerpts are for the officer, never for a model."""
    from loan_system import guard
    ev = dict(f.evidence or {})
    if f.code == guard.CODE:
        return {"document": ev.get("document"), "kinds": ev.get("kinds"),
                "pages": sorted({h.get("page") for h in ev.get("hits") or [] if h.get("page")})}
    return guard.clean_tool_result(ev)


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


TERM_TEXT = {"person_emp_exp": "years of employment", "person_education": "education",
             "person_home_ownership": "home ownership", "loan_intent": "loan purpose",
             "loan_int_rate": "interest rate", "loan_percent_income": "loan as share of income",
             "credit_score": "credit score", "cb_person_cred_hist_length": "credit history length",
             "loan_amnt": "loan amount", "person_income": "income"}


def _money(v) -> str:
    return "not available" if v is None else f"${float(v):,.2f}"


def _term(name: str) -> str:
    return " × ".join(TERM_TEXT.get(p.strip(), p.strip()) for p in str(name).split("&"))


def case_summary(data: dict) -> str:
    """The snapshot as the plain text both decision modes receive: every value with its limit.
    Built by code only from the snapshot (rule 20); no name, gender or age."""
    loan, form, risk = data["loan"], data["form"], data.get("risk") or {}
    limits = data["rule_limits"]
    calcs = {c["metric"]: c for c in data["calculations"]}
    lines = [f"Loan application {data['application_id']} (snapshot of the shared checks).", "",
             "LOAN REQUEST",
             f"- Amount: {_money(loan['amount'])}; purpose: {loan['intent']}; interest rate: "
             f"{loan['interest_rate']}%; term: {loan['term_months'] or 36} months"
             + ("" if loan["term_months"] else " (assumed)"),
             "", "APPLICANT (from the form)",
             f"- Education: {form.get('person_education')}; home ownership: "
             f"{form.get('person_home_ownership')}",
             f"- Credit score: {form.get('credit_score')} (minimum {limits['min_credit_score']}); "
             f"previous default on file: {form.get('previous_loan_defaults_on_file')}",
             "", "INCOME",
             f"- Stated annual income: {_money(form.get('person_income'))}",
             f"- Documented annual income (pay stub, computed by code): "
             f"{_money(data.get('documented_income'))}"]
    stated, documented = form.get("person_income"), data.get("documented_income")
    if stated and documented:
        gap = abs(stated - documented) / stated
        lines.append(f"- Gap between them: {gap:.1%} (limit {limits['max_income_mismatch']:.0%})")
    docs = data.get("documents") or {}
    stub, bank = docs.get("pay_stub") or {}, docs.get("bank_statement") or {}

    def val(d, k):
        return (d.get(k) or {}).get("value")
    if stub:
        lines.append(f"- Pay stub: employer {val(stub, 'employer')}; pay frequency "
                     f"{val(stub, 'pay_period')}; gross pay {_money(val(stub, 'gross_pay'))}; pay date "
                     f"{val(stub, 'pay_date')}")
    if bank:
        lines.append(f"- Bank statement: {val(bank, 'bank_name')}, {val(bank, 'statement_period_start')} "
                     f"to {val(bank, 'statement_period_end')}; opening {_money(val(bank, 'opening_balance'))}, "
                     f"closing {_money(val(bank, 'closing_balance'))}, total deposits "
                     f"{_money(val(bank, 'total_deposits'))}")
        try:
            rows = json.loads(val(bank, "transactions") or "[]")
        except ValueError:
            rows = []
        deposits = [r for r in rows if r.get("amount", 0) > 0]
        if deposits:
            lines.append("- Deposits listed: " + "; ".join(
                f"{r['date']} {r['description']} {_money(r['amount'])}" for r in deposits))
    pending = [f"{t}.{k}" for t, fields in docs.items() for k, f in fields.items()
               if f.get("needs_review") and not f.get("verified_by_human")]
    if pending:
        lines.append("- Fields not confirmed yet (need the officer): " + ", ".join(pending))
    lines += ["", "CALCULATIONS (code)"]
    names = {"loan_to_income": ("Loan-to-income", limits["max_loan_to_income"]),
             "payment_to_income": ("Payment-to-income", limits["max_payment_to_income"]),
             "monthly_payment": ("Monthly payment", None)}
    for metric, (label, limit) in names.items():
        c = calcs.get(metric)
        if c is None:
            continue
        value = _money(c["value"]) if metric == "monthly_payment" else c["value"]
        lines.append(f"- {label}: {value}" + (f" (limit: below {limit})" if limit is not None else "")
                     + (f"; {'; '.join(c['assumptions'])}" if c.get("assumptions") else ""))
    lines += ["", "FLAGS (rules and consistency checks, code)"]
    if not data["flags"]:
        lines.append("- none")
    for f in data["flags"]:
        ev = f.get("evidence") or {}
        if f["source"] == "pattern":
            lines.append(f"- {f['code']} ({f['severity']}, pattern review): {ev.get('description', '')}")
        else:
            lines.append(f"- {f['code']} ({f['severity']}, {f['source']}): value {ev.get('value')}, "
                         f"limit {ev.get('limit')}")
    lines += ["", "RISK SCORE (EBM model)"]
    if risk:
        lines.append(f"- Probability of default: {risk['default_probability']:.1%} "
                     f"(model {risk['model_version']})")
        if risk.get("top_risk_drivers"):
            lines.append("- Raising the risk: " + "; ".join(
                f"{_term(k)} {v:+.3f}" for k, v in risk["top_risk_drivers"]))
        if risk.get("top_protective_factors"):
            lines.append("- Lowering the risk: " + "; ".join(
                f"{_term(k)} {v:+.3f}" for k, v in risk["top_protective_factors"]))
        lines.append("  (contributions in log-odds; positive raises the risk)")
    else:
        lines.append("- not available")
    return "\n".join(lines)

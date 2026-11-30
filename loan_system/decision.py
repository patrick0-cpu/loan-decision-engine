"""The decision step (workflow steps 7 and 8): two modes over the same input snapshot.

Both modes read only the snapshot (rule 20) through its case summary, and produce the same
answer shape (recommendation, reason codes, explanation, confidence), checked by the same step 8
validation. Neither mode decides: the officer does (rule 11).

- Mode B, `kev` (default): Kev 4B answers typed questions: Q1 the recommendation (choice),
  Q2 for each applicable reason whether it is a principal reason for an adverse decision,
  Q3 whether the documents are consistent about income and employment. The explanation is a
  template filled by code from the snapshot and Kev's scores.
- Mode A, `qwen`: one Qwen call, thinking on, the case summary as input, no tools, a JSON schema
  (consistency findings citing snapshot fields, recommendation, ranked reason codes,
  explanation, confidence). At most one retry when the reply has a fixable problem.
"""
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session

from loan_system import kev
from loan_system import llm
from loan_system.snapshot import case_summary
from loan_system.validation import (GENERAL_REASONS, RECOMMENDATIONS, fixable_failures,
                        validate_recommendation)

MODES = ("kev", "qwen")
KEV_UNCERTAIN_MARGIN = 0.2   # top two Q1 probabilities closer than this: the gatekeeper marks
KEV_TOP_REASONS = 4
KEV_REASON_MIN = 0.5         # a reason counts as principal at or above this score
MAX_QWEN_ATTEMPTS = 2

REC_CRITERIA = {
    "approve": "the facts support approving the loan: no critical flag, acceptable risk",
    "deny": "the facts support denying the loan: critical flags or high risk",
    "refer": "the facts are mixed or incomplete, so a person must look closer before deciding",
}


@dataclass
class DecisionResult:
    mode: str
    answer: Optional[dict] = None          # recommendation, reason_codes, explanation, confidence
    failures: list[str] = field(default_factory=list)
    error: Optional[str] = None            # KEV_UNAVAILABLE / LLM error text
    review_reasons: list[str] = field(default_factory=list)  # extra gatekeeper reasons
    findings: list[dict] = field(default_factory=list)
    kev_scores: dict[str, float] = field(default_factory=dict)
    attempts: int = 0
    seconds: float = 0.0

    def record(self) -> dict:
        return {"mode": self.mode, "answer": self.answer, "failures": self.failures,
                "error": self.error, "review_reasons": self.review_reasons,
                "findings": self.findings, "kev_scores": self.kev_scores,
                "attempts": self.attempts, "seconds": self.seconds}


def _codes(data: dict) -> tuple[list[str], list[str]]:
    """(flag codes, MODEL_DRIVER codes) from the snapshot."""
    flags = list(dict.fromkeys(f["code"] for f in data["flags"]))
    risk = data.get("risk") or {}
    drivers = [f"MODEL_DRIVER:{t}" for t in (risk.get("contributions") or {})]
    return flags, drivers


def allowed_codes(data: dict) -> list[str]:
    flags, drivers = _codes(data)
    return list(dict.fromkeys(flags + drivers + GENERAL_REASONS))


def field_paths(data: dict) -> list[str]:
    """Snapshot fields a consistency finding may cite."""
    paths = [f"form.{k}" for k in data["form"]] + ["documented_income"]
    for doc_type, fields in (data.get("documents") or {}).items():
        paths += [f"{doc_type}.{name}" for name in fields]
    paths += [f"calculations.{c['metric']}" for c in data["calculations"]]
    paths += [f"flags.{f['code']}" for f in data["flags"]] + ["risk.default_probability"]
    return list(dict.fromkeys(paths))


def _validate(answer, data: dict, extra: Any = None) -> list[str]:
    risk = data.get("risk") or {}
    flags = [{"code": f["code"], "severity": f["severity"], "source": f["source"]}
             for f in data["flags"]]
    # Numbers may only come from the snapshot (and the case summary rendered from it).
    return validate_recommendation(answer, tool_results=[data, case_summary(data), extra], flags=flags,
                                   default_probability=risk.get("default_probability"),
                                   contribution_terms=list(risk.get("contributions") or {}))


# ------------------------------------------------------------------ Mode B: Kev

def _keyword(code: str) -> str:
    return "reason_" + re.sub(r"[^A-Za-z0-9]+", "_", code).strip("_")


def kev_questions(data: dict) -> tuple[dict, dict[str, str]]:
    """The typed questions (Q1 to Q3) and keyword -> reason code for Q2."""
    flags, _ = _codes(data)
    risk = data.get("risk") or {}
    drivers = [f"MODEL_DRIVER:{t}" for t, _ in (risk.get("top_risk_drivers") or [])]
    reasons = list(dict.fromkeys(flags + drivers))
    q: dict[str, dict] = {"rec": {"type": "choice", "instructions":
                                  "Which recommendation fits this loan application, given every "
                                  "value and limit in the case?", "criteria": dict(REC_CRITERIA)}}
    codes = {}
    for code in reasons:
        kw = _keyword(code)
        codes[kw] = code
        q[kw] = {"type": "noul", "instructions":
                 f"Is {code} a principal reason for an adverse decision on this application?"}
    q["consistent_income"] = {"type": "noul", "instructions":
                              "Are the documents consistent with each other and with the form "
                              "about income?"}
    q["consistent_employment"] = {"type": "noul", "instructions":
                                  "Are the documents consistent with each other about employment "
                                  "(employer and pay schedule)?"}
    return q, codes


def explain_kev(data: dict, rec: str, probs: dict, reasons: list[tuple[str, float]],
                consistency: dict) -> str:
    """The explanation, filled by code from the snapshot and Kev's scores (no generated text)."""
    risk = data.get("risk") or {}
    parts = [f"Kev's recommendation: {rec} (approve {probs.get('approve', 0):.2f}, deny "
             f"{probs.get('deny', 0):.2f}, refer {probs.get('refer', 0):.2f})."]
    if risk:
        parts.append(f"The model's probability of default is {risk['default_probability']:.1%}.")
    flagged = [f"{f['code']} ({f['severity']})" for f in data["flags"]]
    parts.append("Flags: " + (", ".join(flagged) if flagged else "none") + ".")
    if reasons:
        parts.append("Principal reasons if the decision is adverse: "
                     + ", ".join(f"{c} {s:.2f}" for c, s in reasons) + ".")
    parts.append(f"Documents consistent about income {consistency.get('consistent_income', 0):.2f}, "
                 f"about employment {consistency.get('consistent_employment', 0):.2f} "
                 "(Kev's scores).")
    return " ".join(parts)


def run_kev(session: Session, app_id: int, snapshot_hash: str, data: dict) -> DecisionResult:
    out = DecisionResult("kev")
    t0 = time.monotonic()
    questions, codes = kev_questions(data)
    try:
        reply = kev.ask(session, application_id=app_id, snapshot_hash=snapshot_hash,
                        purpose="decision", state={"case": case_summary(data)},
                        questions=questions, step="decision")
    except kev.KevUnavailable as exc:
        out.error = f"KEV_UNAVAILABLE: {exc}"
        out.review_reasons = ["KEV_UNAVAILABLE"]
        out.seconds = round(time.monotonic() - t0, 3)
        return out
    out.attempts = 1
    a = reply["answers"]
    probs = {k: float(v) for k, v in (a["rec"].get("probabilities") or {}).items()}
    rec = a["rec"].get("choice")
    if rec not in RECOMMENDATIONS:
        rec = max(probs, key=probs.get) if probs else "refer"
    ranked = sorted(((codes[kw], float(a[kw].get("noul", 0))) for kw in codes),
                    key=lambda t: t[1], reverse=True)
    reasons = [(c, s) for c, s in ranked if s >= KEV_REASON_MIN][:KEV_TOP_REASONS]
    consistency = {k: float(a[k].get("noul", 0)) for k in ("consistent_income", "consistent_employment")}
    out.kev_scores = {f"rec_{k}": v for k, v in probs.items()}
    out.kev_scores.update({_keyword(c): s for c, s in ranked})
    out.kev_scores.update(consistency)
    top = sorted(probs.values(), reverse=True)
    if len(top) >= 2 and top[0] - top[1] < KEV_UNCERTAIN_MARGIN:
        out.review_reasons.append(f"KEV_UNCERTAIN:{top[0] - top[1]:.2f}")
    out.answer = {"recommendation": rec, "reason_codes": [c for c, _ in reasons],
                  "explanation": explain_kev(data, rec, probs, reasons, consistency),
                  "confidence": round(probs.get(rec, 0.0), 4)}
    out.failures = _validate(out.answer, data, extra=a)  # Kev's scores are a number source too
    out.seconds = round(time.monotonic() - t0, 3)
    return out


# ------------------------------------------------------------------ Mode A: Qwen, summary only

SYSTEM_A = (
    "You are the Decision Coordinator of a loan review system. You receive the case summary of "
    "one application: every fact and limit was computed by code from the applicant's form and "
    "documents. You never approve or deny: you recommend, and a loan officer decides.\n"
    "Tasks:\n"
    "1. consistency_findings: inconsistencies between the documents and the form that matter "
    "for the decision. Each finding cites the snapshot fields it rests on (from the allowed "
    "list). An empty list is fine.\n"
    "2. recommendation: approve, deny or refer (refer when facts are mixed or incomplete).\n"
    "3. reason_codes: the codes that apply, most important first, from the allowed list.\n"
    "4. explanation: two to four plain sentences for the officer.\n"
    "5. confidence: 0 to 1.\n"
    "Rules: use only numbers printed in the case summary, exactly as printed; never calculate a "
    "new number. Never approve when a critical flag exists. Reply with JSON only.")


def schema_a(data: dict) -> dict:
    return {"type": "object", "properties": {
        "consistency_findings": {"type": "array", "items": {"type": "object", "properties": {
            "finding": {"type": "string"},
            "fields": {"type": "array", "items": {"type": "string", "enum": field_paths(data)}}},
            "required": ["finding", "fields"]}},
        "recommendation": {"type": "string", "enum": list(RECOMMENDATIONS)},
        "reason_codes": {"type": "array", "items": {"type": "string", "enum": allowed_codes(data)}},
        "explanation": {"type": "string"},
        "confidence": {"type": "number"}},
        "required": ["consistency_findings", "recommendation", "reason_codes", "explanation",
                     "confidence"]}


def _finding_failures(answer: dict, data: dict) -> list[str]:
    allowed = set(field_paths(data))
    bad = []
    for f in answer.get("consistency_findings") or []:
        if not isinstance(f, dict) or not f.get("fields"):
            bad.append("a finding cites no snapshot field")
            continue
        bad += [p for p in f["fields"] if p not in allowed]
        bad += unsupported(f.get("finding", ""), data)
    return [f"FINDING: {', '.join(map(str, bad))}"] if bad else []


def unsupported(text: str, data: dict) -> list[str]:
    from loan_system.validation import unsupported_numbers
    return unsupported_numbers(text, [data, case_summary(data)])


def run_qwen(session: Session, app_id: int, snapshot_hash: str, data: dict,
             model: Optional[str] = None) -> DecisionResult:
    out = DecisionResult("qwen")
    t0 = time.monotonic()
    model = model or llm.active_model()
    allowed = allowed_codes(data)
    messages = [{"role": "system", "content": SYSTEM_A},
                {"role": "user", "content": case_summary(data) + "\n\nAllowed reason codes: "
                 + ", ".join(allowed) + "\nAllowed fields to cite: " + ", ".join(field_paths(data))}]
    retry_reason = None
    try:
        for attempt in range(1, MAX_QWEN_ATTEMPTS + 1):
            out.attempts = attempt
            reply = llm.chat(messages, purpose="decision: case summary (mode A)", step="decision",
                             model=model, schema=schema_a(data), think=True, session=session,
                             application_id=app_id, attempt=attempt, retry_reason=retry_reason)
            try:
                answer = json.loads(reply.content)
            except ValueError as exc:
                answer, failures = None, [f"SCHEMA: invalid JSON ({exc})"]
            else:
                failures = _validate(answer, data)
                if isinstance(answer, dict):
                    failures += _finding_failures(answer, data)
            fixable = fixable_failures(failures)
            if not fixable or attempt == MAX_QWEN_ATTEMPTS:
                break
            retry_reason = "; ".join(fixable)
            messages = messages + [
                {"role": "assistant", "content": reply.content},
                {"role": "user", "content": "Your reply had these problems: " + retry_reason
                 + ". Reply again with corrected JSON."}]
    except llm.LLMError as exc:
        out.error = str(exc)
        out.review_reasons = ["LLM_UNAVAILABLE" if "unavailable" in str(exc).lower() else "LLM_ERROR"]
        out.seconds = round(time.monotonic() - t0, 3)
        return out
    if isinstance(answer, dict):
        out.findings = [f for f in answer.get("consistency_findings") or [] if isinstance(f, dict)]
        out.answer = {k: answer.get(k) for k in ("recommendation", "reason_codes", "explanation",
                                                 "confidence")}
    out.failures = failures
    out.seconds = round(time.monotonic() - t0, 3)
    return out


def run(mode: str, session: Session, app_id: int, snapshot_hash: str, data: dict,
        model: Optional[str] = None, use_llm: bool = True) -> DecisionResult:
    if mode == "kev":
        return run_kev(session, app_id, snapshot_hash, data)
    if not use_llm:
        return DecisionResult("qwen", error="LLM unavailable: the school server did not answer",
                              review_reasons=["LLM_UNAVAILABLE"])
    return run_qwen(session, app_id, snapshot_hash, data, model)

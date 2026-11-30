"""The dashboard's chat assistant: answers an officer's questions with read-only tools.

It never makes or changes a decision. Every number in an answer must come from a tool result
(the same check as output validation); an answer that fails is shown with a warning, not hidden.
At most 6 tool calls per question, thinking on. When the model asks for several tools in one
turn they run at the same time, each with its own database session and a timeout
(TOOL_TIMEOUT_SECONDS), and their results go back in the order the model asked. Each tool call
writes an audit_log row (actor "model", purpose "assistant", with its start time and duration);
the questions and answers themselves are not stored.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from loan_system import llm
from loan_system import query
from loan_system.calculations import RULES
from loan_system.coordinator import tool_get_application, tool_score_risk
from loan_system.db import Application, log
from loan_system.validation import unsupported_numbers

MAX_TOOL_CALLS = 6
TOOL_TIMEOUT_SECONDS = 30
TOOL_TIMEOUTS = {"create_review": 300}  # the review writes its text with the chat model
PARALLEL = True  # False runs a turn's tools one after the other (tests compare both)

FLAG_MEANINGS = {
    "INCOME_MISSING": "critical: income is zero, negative or missing, so no ratio can be computed",
    "PAYMENT_TO_INCOME_HIGH": "warning: monthly payment / monthly income at or above the limit",
    "LOAN_TO_INCOME_HIGH": "warning: loan amount / annual income at or above the limit",
    "CREDIT_SCORE_BELOW_MINIMUM": "critical: credit score below the minimum",
    "PREVIOUS_DEFAULT_ON_FILE": "critical: the applicant has a previous loan default on file",
    "RATIO_INCONSISTENT": "warning: the loan-to-income given on the form differs from the "
                          "calculated one by more than the rounding tolerance",
    "INCOME_MISMATCH": "critical: income on the pay stub differs from stated income by more "
                       "than the limit",
    "DEPOSITS_INCOME_INCONSISTENT": "warning (consistency check): payroll deposits per month "
                                    "are outside the expected share of stated monthly income",
    "PAY_FREQUENCY_INCONSISTENT": "warning (consistency check): the number of payroll deposits "
                                  "doesn't fit the pay stub's pay frequency",
    "EMPLOYER_NAME_INCONSISTENT": "warning (consistency check): an employer named in the "
                                  "deposits differs from the pay stub's employer",
    "DOCUMENT_TYPE_MISMATCH": "critical (document check): the upload is not the kind of document of "
                              "its slot (d1, confirmed by code: none of the slot's fields found)",
    "DOCUMENT_NAME_MISMATCH": "critical (document check): the document shows another person's name "
                              "(d1, confirmed by code: the applicant's name isn't in its text)",
    "DOCUMENT_UNREADABLE": "warning (document check): the document is cut off, blurry or missing a page, "
                           "and some fields need review",
    "DOCUMENT_CHECK_DISAGREES": "warning (document check): d1 and code disagree about a document",
    "UNTRUSTED_CONTENT": "critical (content guard): text in a document or the form looks like an "
                         "instruction, is hidden, uses invisible characters or is too long; removed "
                         "from model inputs",
    "pattern flags": "warning: an inconsistency found by the LLM pattern review, kept only if "
                     "the document fields it cites exist",
}

def explain_feature(scorer, feature: str) -> dict:
    shapes = (scorer.metadata or {}).get("shape_functions") or {}
    if feature not in shapes or shapes[feature]["type"] == "pair":
        return {"error": f"feature must be one of: {', '.join(scorer.features)}"}
    sh = shapes[feature]
    importance = scorer.metadata.get("feature_importance", {}).get(feature)
    if sh["type"] == "categorical":
        points = [{"value": x, "contribution": c} for x, c in zip(sh["x"], sh["contribution"])]
    else:
        idx = np.unique(np.linspace(0, len(sh["x"]) - 1, 12).round().astype(int))
        points = [{"from": sh["x"][i], "contribution": sh["contribution"][i]} for i in idx]
    return {"feature": feature, "type": sh["type"], "importance": importance,
            "shape": points, "model_version": scorer.model_version,
            "how_to_read": "Contribution to the log-odds of default at each feature value; "
                           "positive raises risk, negative lowers it."}


def get_rules() -> dict:
    return {"rules": RULES, "flags": FLAG_MEANINGS,
            "source": "Limits come from the dataset analysis (cleaned rows, a band is high risk "
                      "when its default rate is at least 1.5 times the average)."}


def get_recommendation(session: Session, app: Application) -> dict:
    rec = max(app.recommendations, key=lambda r: r.id) if app.recommendations else None
    if rec is None:
        return {"application_id": app.id, "recommendation": None}
    return {"application_id": app.id, "status": app.status,
            "recommendation": rec.recommendation, "reason_codes": rec.reason_codes,
            "confidence": rec.confidence, "passed_validation": rec.passed_validation,
            "marked_for_additional_review": rec.marked_for_additional_review,
            "review_reasons": rec.review_reasons, "explanation": rec.explanation,
            "note": "A recommendation only. The loan officer makes the final decision."}


def _app_param(context: bool) -> dict:
    if context:
        return {"type": "object", "properties": {}, "required": []}
    return {"type": "object", "properties": {"application_id": {"type": "integer"}},
            "required": ["application_id"]}


def tool_definitions(context_app_id: Optional[int]) -> list[dict]:
    ctx = context_app_id is not None
    app_note = (f" (the application on screen, #{context_app_id}; no argument needed)" if ctx
                else " for the given application_id")
    defs = [
        ("get_application", "Form data, loan request, earlier applications, documents and "
                            "extracted fields" + app_note, _app_param(ctx)),
        ("get_recommendation", "The stored recommendation, its validation result and review "
                               "reasons" + app_note, _app_param(ctx)),
        ("score_risk", "The stored risk score: probability, contributions, top drivers"
                       + app_note, _app_param(ctx)),
        ("query_data", "Counts, rates, averages and shares from the database, by filling a "
                       "query spec (you never write SQL). Sources and columns: " + query.describe()
                       + ". default_rate (historical_loans only) is the share with loan_status 1. "
                       "The risk model was trained on historical_loans with "
                       "previous_default_on_file eq No. chart: bar, line, pie or none.",
         query.spec_schema()),
        ("explain_feature", "How the risk model sees one feature (its shape function)",
         {"type": "object", "properties": {"feature": {"type": "string"}},
          "required": ["feature"]}),
        ("get_rules", "The rule thresholds and what each flag means",
         {"type": "object", "properties": {}, "required": []}),
        ("create_review", "Create a review of the whole system's progress (applications, times, "
                          "escalations, approvals, outbox, Kev and officers, costs) for a period, saved "
                          "as a file the officer can open and download. Code computes every number.",
         {"type": "object", "properties": {"period": {"type": "string",
                                                      "enum": ["today", "week", "month", "all"]}},
          "required": ["period"]}),
    ]
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": p}}
            for n, d, p in defs]


def system_prompt(context_app_id: Optional[int], features: list[str]) -> str:
    where = (f"The officer is looking at application #{context_app_id}; questions like \"this "
             "one\" refer to it." if context_app_id is not None else
             "No application is selected; ask for an application id if a question needs one.")
    return f"""You are the assistant in a loan decision support dashboard. You answer a loan
officer's questions about the portfolio data, the risk model and applications, in plain
language, using the tools. {where}

Rules:
- Every number you state must come from a tool result. Do not calculate new numbers.
- You cannot make, change or recommend a final decision. If asked to approve, deny or change an
  application, decline politely, say the loan officer decides on the review page, and offer to
  explain the stored recommendation instead.
- You never change data; all tools are read-only.
- Do not use gender or age to explain an individual application. If asked, say the model does not
  use them and point to the fairness section of the Model page.
- Keep answers short: a few sentences or a small list. For data questions use query_data; its
  table and chart are shown under your answer, so summarize them instead of repeating every row.
- Model features you can explain: {", ".join(features)}."""


@dataclass
class Answer:
    text: str
    tool_calls: list[dict] = field(default_factory=list)  # tool, arguments, asked, ok, seconds, started
    model: str = ""
    queries: list[dict] = field(default_factory=list)  # query_data results, shown as tables and charts
    reports: list[dict] = field(default_factory=list)  # reviews created (path, file, period)
    unsupported_numbers: list[str] = field(default_factory=list)
    limit_reached: bool = False


def ask(question: str, history: list[dict], *, engine, scorer,
        context_app_id: Optional[int] = None, model: Optional[str] = None,
        role: Optional[str] = None) -> Answer:
    """One chat question, inside an AGENT span when tracing is on."""
    from loan_system import tracing
    with tracing.span("assistant", "AGENT", **{"input.value": question,
                                                "application_id": context_app_id}) as sp:
        a = _ask(question, history, engine=engine, scorer=scorer, context_app_id=context_app_id,
                 model=model, role=role)
        sp.set(**{"output.value": a.text, "tool_calls": [c["tool"] for c in a.tool_calls]})
        return a


def _ask(question: str, history: list[dict], *, engine, scorer,
         context_app_id: Optional[int] = None, model: Optional[str] = None,
         role: Optional[str] = None) -> Answer:
    """Answer one question. history holds earlier {role, content} turns of this browser session.
    `role` is the signed-in user's: the one tool that writes a file (create_review) is offered only
    to roles that may review."""
    from loan_system import auth
    tools = tool_definitions(context_app_id)
    if role is not None and not auth.can(role, "review"):
        tools = [t for t in tools if t["function"]["name"] != "create_review"]
    names = {t["function"]["name"] for t in tools}
    messages = ([{"role": "system", "content": system_prompt(context_app_id, scorer.features)}]
                + history[-10:] + [{"role": "user", "content": question}])
    results: list[Any] = []
    calls: list[dict] = []
    queries: list[dict] = []
    reports: list[dict] = []
    limit = False
    model = model or llm.active_model()
    think = llm.capable(model, "thinking")  # a model that can't think rejects think=true
    with Session(engine) as s:
        while True:
            try:
                reply = llm.chat(messages, purpose="assistant", step="assistant", model=model,
                                 tools=None if limit else tools, think=think, session=s,
                                 application_id=context_app_id, tool_calls_so_far=len(calls))
            except llm.LLMError:
                s.commit()  # the failed call's audit row is kept (rule 12)
                raise
            messages.append({"role": "assistant", "content": reply.content,
                             **({"tool_calls": reply.tool_calls} if reply.tool_calls else {})})
            if not reply.tool_calls or limit:
                break
            batch = reply.tool_calls[:max(0, MAX_TOOL_CALLS - len(calls))]
            if len(batch) < len(reply.tool_calls):
                limit = True
            for name, args, result, info in run_tools(s, batch, names, context_app_id, engine, scorer, model):
                calls.append({"tool": name, "arguments": args, "asked": asked(args),
                              "ok": "error" not in result, **info})
                results.append(result)
                if name == "query_data" and "error" not in result:
                    queries.append(result)
                if name == "create_review" and result.get("path"):
                    reports.append({"path": result["path"], "file": result["file"], "period": result["period"]})
                # Control 1: a name or description in the database can't instruct the chat model.
                from loan_system import guard
                messages.append({"role": "tool", "tool_name": name,
                                 "content": json.dumps(guard.clean_tool_result(result), default=str)})
            if limit:
                messages.append({"role": "user", "content": "Tool-call limit reached; "
                                 "answer with what you have."})
        s.commit()
    text = reply.content.strip() or "(no answer)"
    return Answer(text=text, tool_calls=calls, queries=queries, model=reply.model, reports=reports,
                  unsupported_numbers=unsupported_numbers(text, results), limit_reached=limit)


def asked(args: dict) -> str:
    """A short text of what a tool was asked, for the "tools used" list under an answer."""
    if not args:
        return "(no arguments)"
    text = ", ".join(f"{k}={json.dumps(v, default=str)}" for k, v in args.items())
    return text if len(text) <= 90 else text[:87] + "..."


def run_tools(session: Session, batch: list[dict], names: set[str], context_app_id: Optional[int],
              engine, scorer, model: Optional[str] = None) -> list[tuple[str, dict, dict, dict]]:
    """Run one turn's tool calls at the same time, each in its own session with a timeout; the
    results come back in the order the model asked. The audit rows are written in that order."""
    from loan_system import tracing

    def one(call):
        started = time.monotonic()
        at = datetime.now(timezone.utc)
        with Session(engine) as own, tracing.span(
                f"tool: {(call.get('function') or {}).get('name')}", "TOOL") as tsp:
            name, args, result, log_app = execute_tool(own, call, names, context_app_id, scorer, engine, model)
            tsp.set(**{"tool.name": name, "ok": "error" not in result})
        return name, args, result, log_app, at, round(time.monotonic() - started, 3)

    out = []
    with ThreadPoolExecutor(max_workers=max(1, len(batch)) if PARALLEL else 1) as pool:
        futures = [pool.submit(one, c) for c in batch]
        for call, fut in zip(batch, futures):
            limit = TOOL_TIMEOUTS.get((call.get("function") or {}).get("name"), TOOL_TIMEOUT_SECONDS)
            try:
                name, args, result, log_app, at, secs = fut.result(timeout=limit)
            except FutureTimeout:
                fn = call.get("function") or {}
                name, args, log_app = str(fn.get("name")), _args(fn), None
                result = {"error": f"the tool didn't answer within {limit} s"}
                at, secs = datetime.now(timezone.utc), float(limit)
            info = {"started": at.isoformat(timespec="milliseconds"), "seconds": secs}
            log(session, "assistant", "model", f"tool call: {name}", log_app, purpose="assistant",
                tool=name, arguments=args, ok="error" not in result, started_at=info["started"],
                duration_seconds=secs, parallel=len(batch))
            out.append((name, args, result, info))
    return out


def _args(fn: dict) -> dict:
    args = fn.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    return args if isinstance(args, dict) else {}


def execute_tool(session: Session, call: dict, names: set[str], context_app_id: Optional[int],
                 scorer, engine=None, model: Optional[str] = None) -> tuple[str, dict, dict, Optional[int]]:
    """One tool call in its own session. Returns (name, arguments, result, application id for
    the audit row)."""
    fn = call.get("function") or {}
    name, args = fn.get("name"), _args(fn)
    result: dict
    if name not in names:
        result = {"error": f"Unknown tool {name!r}."}
    elif name in ("get_application", "get_recommendation", "score_risk"):
        app_id = context_app_id if context_app_id is not None else args.get("application_id")
        app = session.get(Application, app_id) if isinstance(app_id, int) else None
        if app is None:
            result = {"error": f"No application with id {app_id!r}."}
        elif name == "get_application":
            result = tool_get_application(session, app)
        elif name == "get_recommendation":
            result = get_recommendation(session, app)
        else:
            result = (tool_score_risk(session, app, scorer) if app.risk_scores
                      else {"error": "This application has no stored risk score."})
    elif name == "query_data":
        result = query.run(args)
    elif name == "explain_feature":
        result = explain_feature(scorer, args.get("feature"))
    elif name == "create_review":
        from loan_system import reports
        r = reports.create_review(engine, str(args.get("period") or "all"), model=model)
        result = {"error": r["error"]} if not r.get("path") else {"file": r["file"], "path": r["path"], "period": r["period"],
                                         "facts": r["facts"], "unverified_numbers": r["unverified_numbers"],
                                         "note": "The review is saved; the officer can open and download it "
                                                 "under this answer."}
    else:
        result = get_rules()
    log_app = context_app_id if context_app_id is not None else (
        args.get("application_id") if isinstance(args.get("application_id"), int)
        and session.get(Application, args.get("application_id")) else None)
    return str(name), args, result, log_app

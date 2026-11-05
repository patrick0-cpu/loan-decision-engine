"""The whole application workflow, steps 1 to 9, used by the dashboard and the evaluation.

    1  completeness check        code
    2  Document Reader           code (text layer, then OCR); LLM vision only for fields they
                                 can't read (EXTRACTION_MODE=hybrid), else the officer
    3  extraction validation     code (computes annual income)
    4  Financial Calculator      code
    5a rule checks               code, plus consistency checks across the documents (code)
    6  Risk Scorer               ML (EBM), then the input snapshot (code)
    7  decision                  Kev 4B (typed questions), the only official mode. Both modes
                                 read only the snapshot. With SHADOW_MODE=true (every case) or
                                 sample (every Nth case), Qwen (one call on the case summary)
                                 runs as an unofficial record after the case is in review
                                 (a shadow_decision event for the worker), so it never delays it
    8  output validation         code
    9  Review Gatekeeper         code; then Kev scores the case's queue priority (H5)
    10 loan officer review       human, on the review page (never here)

Run state lives in the database, not in memory: every step commits its results (and an audit
row) as soon as it finishes and updates applications.current_step. continue_application() looks
at what the current run has already saved and runs only the missing steps, so the same code
serves a fresh run, a Resume after an interruption, and a Re-run after an officer's correction.
If Kev is unavailable, there is no recommendation and no Qwen backup: the application is saved
with calculations, rule checks and the risk score, recommended refer, and marked
KEV_UNAVAILABLE for additional review. The school server is needed only for the vision fallback
of the Document Reader (and the chat assistant).
"""
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

import consistency
import decision
import llm
import queue_priority
import settings
import tracing
from calculations import FORMULAS, CalcResult, check_rules, run_calculations
from coordinator import documented_income, stored_form
from db import (Applicant, Application, AuditLog, Calculation, ExtractedField, Flag,
                Recommendation, RiskScore, log, utcnow)
from document_reader import PERIODS_PER_YEAR
from documents import DOC_TYPES, DocumentError, save_document
from extraction import extract_document
from snapshot import build as build_snapshot
from state_machine import can, transition
from validation import gatekeeper

REQUIRED_FIELDS = ["full_name", "person_income", "person_education", "person_home_ownership",
                   "loan_amnt", "loan_intent", "loan_int_rate", "credit_score",
                   "previous_loan_defaults_on_file"]
OPTIONAL_FIELDS = ["loan_percent_income", "term_months"]
STEPS = ["Completeness check", "Document Reader", "Extraction validation", "Calculations",
         "Rule checks", "Consistency checks", "Risk score", "Decision", "Output validation",
         "Gatekeeper"]
# Applicant profile columns and the form fields they come from.
PROFILE = {"education": "person_education", "annual_income": "person_income",
           "employment_years": "person_emp_exp", "home_ownership": "person_home_ownership",
           "credit_score": "credit_score", "credit_history_years": "cb_person_cred_hist_length"}
# A run in one of these states that stops making progress counts as interrupted.
RUNNING_STATUSES = ("submitted", "processing")


@contextmanager
def _run(run_id: Optional[str] = None):
    """Use the active run id, or start a new run (new, resume and re-run each get one)."""
    from db import current_run_id, run_context
    if current_run_id() is not None and run_id is None:
        yield current_run_id()
    else:
        with run_context(run_id) as rid:
            yield rid

# finish() names some steps differently from begin(); map them for the timeline.
STEP_ALIAS = {"risk_score": "risk_scoring"}

Progress = Callable[[str, str, str], None]  # (step, state: running/done/skipped/failed, detail)


def interrupted_after() -> timedelta:
    """A run counts as interrupted after this long without progress (INTERRUPTED_AFTER_MINUTES,
    default 15)."""
    return timedelta(minutes=float(os.getenv("INTERRUPTED_AFTER_MINUTES") or 15))


@dataclass
class WorkflowResult:
    application_id: int
    status: str
    stopped_incomplete: list[str] = field(default_factory=list)
    llm_used: bool = False
    marked: bool = False
    review_reasons: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    steps_run: list[str] = field(default_factory=list)


def missing_items(form: dict, files: dict) -> list[str]:
    missing = [f for f in REQUIRED_FIELDS if form.get(f) in (None, "")]
    missing += [f"document: {t}" for t in DOC_TYPES if not files.get(t)]
    return missing


def _create(session: Session, form: dict, applicant_id: Optional[int]) -> Application:
    profile = {col: form.get(f) for col, f in PROFILE.items()}
    profile["previous_defaults"] = str(form.get("previous_loan_defaults_on_file")).lower() == "yes"
    changes = {}
    if applicant_id is None:
        applicant = Applicant(full_name=form["full_name"], age=None, gender=None, **profile)
    else:
        applicant = session.get(Applicant, applicant_id)
        # The applicant row holds the latest profile; each application keeps the values it was
        # scored with in its intake audit entry and calculations.
        for col, value in profile.items():
            if value is not None and getattr(applicant, col) != value:
                changes[col] = [getattr(applicant, col), value]
                setattr(applicant, col, value)
    app = Application(applicant=applicant, loan_amount=form.get("loan_amnt"),
                      loan_intent=form.get("loan_intent"), interest_rate=form.get("loan_int_rate"),
                      term_months=form.get("term_months"), status="submitted",
                      current_step="intake")
    session.add(app)
    session.flush()
    log(session, "intake", "code",
        "created applicant and application" if applicant_id is None
        else "created application for existing applicant", app.id,
        applicant_id=applicant.id, returning_applicant=applicant_id is not None,
        profile_changes=changes,
        form={k: form.get(k) for k in REQUIRED_FIELDS + OPTIONAL_FIELDS})
    return app


def start_application(form: dict[str, Any], files: dict[str, tuple[str, bytes]], *, engine,
                      applicant_id: Optional[int] = None,
                      progress: Optional[Progress] = None,
                      source_event_id: Optional[str] = None) -> tuple[int, list[str]]:
    """Step 1: create the application and store its documents. Returns (id, missing items)."""
    report = progress or (lambda *a: None)
    report(STEPS[0], "running", "")
    missing = missing_items(form, files)
    if any(m in REQUIRED_FIELDS for m in missing):
        raise ValueError("Required form fields are missing: " + ", ".join(missing))
    with _run() as run_id, Session(engine) as s:
        app = _create(s, form, applicant_id)
        app.current_run_id, app.status_changed_at = run_id, app.created_at
        app.source_event_id = source_event_id
        docs, rejected = [], []
        for doc_type, item in files.items():
            if not item:
                continue
            try:
                docs.append(save_document(s, app.id, doc_type, item[0], item[1]))
            except DocumentError as exc:
                rejected.append(f"document: {doc_type} ({exc})")
        missing += rejected
        if missing:
            app.current_step = "completeness_check"
            log(s, "completeness_check", "code", "stopped: application incomplete", app.id,
                missing=missing)
            transition(s, app, "incomplete")
            s.commit()
            report(STEPS[0], "failed", "Missing: " + ", ".join(missing))
            return app.id, missing
        s.flush()
        log(s, "completeness_check", "code", "application complete", app.id,
            documents=[{"doc_type": d.doc_type, "sha256": d.sha256, "pages": d.page_count}
                       for d in docs])
        app.current_step = "completeness_check"
        transition(s, app, "start_processing")
        s.commit()
        report(STEPS[0], "done", f"{len(docs)} documents stored")
        return app.id, []


def run_application(form: dict[str, Any], files: dict[str, tuple[str, bytes]], *,
                    engine, scorer, applicant_id: Optional[int] = None,
                    model: Optional[str] = None, use_llm: bool = True,
                    progress: Optional[Progress] = None) -> WorkflowResult:
    """Run steps 1 to 9 for one application. files maps doc_type -> (filename, bytes)."""
    started = time.monotonic()
    with _run():
        app_id, missing = start_application(form, files, engine=engine,
                                            applicant_id=applicant_id, progress=progress)
        step1 = round(time.monotonic() - started, 2)
        if missing:
            return WorkflowResult(app_id, "stopped_incomplete", stopped_incomplete=missing,
                                  timings={"completeness": step1}, steps_run=["completeness"])
        result = continue_application(app_id, engine=engine, scorer=scorer, model=model,
                                      use_llm=use_llm, progress=progress)
    result.timings = {"completeness": step1, **result.timings}
    result.steps_run.insert(0, "completeness")
    return result


# ----------------------------------------------------------------------- resumable steps

def _ran(app: Application, step: str, action: Optional[str] = None) -> bool:
    return any(a.step == step and (action is None or a.action == action) for a in app.run_audit())


def _last(app: Application, step: str, action: str) -> Optional[AuditLog]:
    rows = [a for a in app.run_audit() if a.step == step and a.action == action]
    return rows[-1] if rows else None


def llm_problem(app: Application) -> Optional[str]:
    """The first LLM failure recorded in the current run, if any."""
    for a in app.run_audit():
        if a.step == "llm" and a.action == "LLM steps skipped":
            return a.details.get("reason")
        if a.step == "extraction_validation" and (a.details or {}).get("error"):
            return a.details["error"]
    return None


OFFICIAL_MODES = ("kev",)  # the speed test made Kev the only official mode (Part K, item 4)


def decision_mode() -> str:
    """The official decision mode. DECISION_MODE accepts only kev: Kev was 15 times faster
    than Qwen on the decision step (eval/results/2026-11-04/speed_test.md), so by the team's
    decision Mode A (qwen) and A-tools stay for evaluation only (Part K and SHADOW_MODE). Any
    other value is ignored with a warning, and kev is used."""
    mode = settings.get("DECISION_MODE").strip().lower()
    if mode not in OFFICIAL_MODES:
        import warnings
        warnings.warn(f"DECISION_MODE={mode!r} is not an official mode; using kev "
                      "(qwen runs only as the shadow mode, SHADOW_MODE=true or sample)")
        return "kev"
    return mode


def _recommendation_row(app: Application, recorded: dict, flags: list[dict], score,
                        needs_review: bool, official: bool = True) -> Recommendation:
    """The recommendation record of one decision mode (step 9). Without a usable answer the
    recommendation is refer with the rule-based reason codes, marked with the mode's reason
    (KEV_UNAVAILABLE, LLM_UNAVAILABLE, ...)."""
    answer = recorded.get("answer")
    usable = isinstance(answer, dict)
    recommendation = answer.get("recommendation") if usable else None
    if recommendation not in ("approve", "deny", "refer"):
        recommendation = "refer"
    confidence = answer.get("confidence") if usable else None
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) \
            or not 0 <= confidence <= 1:
        confidence = None
    explanation = None
    if usable and isinstance(answer.get("reason_codes"), list):
        reason_codes = [str(c) for c in answer["reason_codes"]]
        explanation = str(answer.get("explanation") or "") or None
    else:  # no usable answer: the reason codes from the rules and the model
        ranked = sorted(score.contributions.items(), key=lambda kv: kv[1], reverse=True)
        reason_codes = ([f"MODEL_DRIVER:{t}" for t, v in ranked if v > 0][:3]
                        + [f["code"] for f in flags])
    failures = recorded.get("failures") if usable else None
    reasons = gatekeeper(flags=flags, validation_failures=failures,
                         extraction_needs_review=needs_review, confidence=confidence,
                         tool_limit_reached=False, llm_error=None)
    reasons = list(dict.fromkeys(reasons + list(recorded.get("review_reasons") or [])))
    return Recommendation(application_id=app.id, recommendation=recommendation,
                          reason_codes=reason_codes, confidence=confidence,
                          passed_validation=None if failures is None else not failures,
                          marked_for_additional_review=bool(reasons), review_reasons=reasons,
                          explanation=explanation, mode=recorded.get("mode"), official=official,
                          snapshot_hash=recorded.get("snapshot_hash"))


def _revalidate(s: Session, app: Application) -> None:
    """Step 3 of a re-run: recompute annual income from the pay stub's current (possibly
    corrected) fields. A new row is added; the earlier one stays."""
    for doc in app.documents:
        if doc.doc_type != "pay_stub":
            continue
        latest = doc.latest_fields()
        gross, period = latest.get("gross_pay"), latest.get("pay_period")
        income = None
        try:
            if gross and period and gross.field_value and period.field_value in PERIODS_PER_YEAR:
                income = round(float(gross.field_value) * PERIODS_PER_YEAR[period.field_value], 2)
        except ValueError:
            income = None
        reviewed = all(f is not None and (f.verified_by_human or not f.needs_review)
                       for f in (gross, period))
        s.add(ExtractedField(document_id=doc.id, field_name="annual_income",
                             field_value=None if income is None else str(income),
                             source_page=gross.source_page if gross else None,
                             extraction_model="code", needs_review=income is None or not reviewed))
        log(s, "extraction_validation", "code", "re-validated after correction", app.id,
            document_id=doc.id, gross_pay=gross.field_value if gross else None,
            pay_period=period.field_value if period else None, annual_income=income)


def _extraction_needs_review(app: Application) -> bool:
    for doc in app.documents:
        fields = doc.latest_fields()
        if not fields:
            return True  # never read
        if any(f.needs_review and not f.verified_by_human for f in fields.values()):
            return True
    return False


def continue_application(app_id: int, *, engine, scorer, model: Optional[str] = None,
                         use_llm: bool = True,
                         progress: Optional[Progress] = None) -> WorkflowResult:
    """Run every step of the current run whose result is missing (steps 2 to 9)."""
    import tracing
    from db import current_run_id
    with _run(), tracing.span("workflow run", "CHAIN", run_id=current_run_id(),
                              application_id=app_id) as sp:
        result = _continue(app_id, engine=engine, scorer=scorer, model=model, use_llm=use_llm,
                           progress=progress)
        sp.set(status=result.status, steps_run=result.steps_run)
        return result


def _continue(app_id: int, *, engine, scorer, model: Optional[str], use_llm: bool,
              progress: Optional[Progress]) -> WorkflowResult:
    from db import current_run_id
    report = progress or (lambda *a: None)
    step_started: dict[str, Any] = {}
    timings: dict[str, float] = {}
    ran: list[str] = []
    clock = time.monotonic()

    step_spans: dict[str, Any] = {}

    def begin(step):  # saved before the step runs, so an interruption shows where it stopped
        app.current_step = step
        step_started[step] = utcnow()
        if step not in step_spans:  # a CHAIN span per step (closed in finish)
            cm = tracing.span(f"step: {step}", "CHAIN", step=step, application_id=app_id)
            step_spans[step] = (cm, cm.__enter__())
        s.commit()

    def finish(step):
        nonlocal clock
        now = time.monotonic()
        timings[step] = round(now - clock, 2)
        ran.append(step)
        clock = now
        # One row per finished step, so a run's timeline shows start, end and duration.
        start = step_started.get(step) or step_started.get(STEP_ALIAS.get(step, ""))
        log(s, "timeline", "code", "step finished", app_id, step_name=step,
            started_at=start.isoformat() if start else None, ended_at=utcnow().isoformat(),
            duration_seconds=timings[step])
        s.commit()
        opened = step_spans.pop(step, None) or step_spans.pop(STEP_ALIAS.get(step, ""), None)
        if opened:
            opened[0].__exit__(None, None, None)

    with Session(engine) as s:
        app = s.get(Application, app_id)
        rerun = app.run_start() is not None
        app.current_run_id = current_run_id()
        s.commit()

        # LLM availability is decided once per run and recorded, so a resumed run is consistent.
        if llm_problem(app) is None:
            reason = None
            if not use_llm:
                reason = "LLM unavailable: LLM steps were turned off for this run"
            elif not llm.available():
                reason = "LLM unavailable: the school server did not answer"
            if reason:
                log(s, "llm", "code", "LLM steps skipped", app_id, reason=reason)
                s.commit()

        # 2-3. Document Reader and extraction validation
        if rerun:
            report(STEPS[1], "skipped", "re-run after a correction: documents are not read again")
            if not _ran(app, "extraction_validation", "re-validated after correction"):
                begin("extraction_validation")
                _revalidate(s, app)
                s.commit()
                finish("extraction_validation")
            report(STEPS[2], "done", "annual income recomputed from the current fields")
        else:
            # Text layer, then OCR, then (hybrid mode, LLM up) Qwen vision for missing fields only.
            report(STEPS[1], "running", "")
            read_now = 0
            for doc in sorted(app.documents, key=lambda d: d.id):
                if doc.extracted_fields:
                    continue  # read in an earlier attempt of this run
                begin("document_reader")
                extract_document(s, doc, model=model, use_llm=llm_problem(app) is None)
                s.commit()  # one document at a time, so a resume keeps finished ones
                read_now += 1
            if read_now:
                finish("document_reader")
            methods = sorted({f.method for d in app.documents for f in d.latest_fields().values()
                              if f.method and f.method != "code"})
            report(STEPS[1], "done", f"{read_now} read now, {len(app.documents) - read_now} earlier"
                   + (f" ({', '.join(methods)})" if methods else ""))
        s.refresh(app)
        income = documented_income(app)
        needs_review = _extraction_needs_review(app)
        if not rerun:
            report(STEPS[2], "failed" if needs_review else "done",
                   "needs review" if needs_review else f"documented income {income:,.2f}"
                   if income else "no documented income")

        # 4. Calculations
        form = stored_form(s, app)
        if not app.current_calculations:
            begin("calculations")
            report(STEPS[3], "running", "")
            for c in run_calculations(form):
                s.add(Calculation(application_id=app_id, metric=c.metric, value=c.value,
                                  inputs=c.inputs, code_used=FORMULAS[c.metric],
                                  assumptions=c.assumptions))
            log(s, "calculations", "code", "ran financial calculations", app_id)
            s.commit()
            finish("calculations")
        calcs = [CalcResult(c.metric, c.value, c.inputs, c.assumptions)
                 for c in app.current_calculations]
        report(STEPS[3], "done", ", ".join(f"{c.metric} {c.value}" for c in calcs))

        # 5a. Rule checks (documented income comes from the pay stub extraction)
        if not _ran(app, "rule_check"):
            begin("rule_check")
            report(STEPS[4], "running", "")
            for f in check_rules(form, calcs, documented_income=income):
                s.add(Flag(application_id=app_id, code=f.code, source="rule", severity=f.severity,
                           evidence=f.evidence))
            log(s, "rule_check", "code", "checked rules", app_id, documented_income=income)
            s.commit()
            finish("rule_check")
        # Consistency checks across the documents (code; source "consistency")
        if not _ran(app, "consistency_check"):
            begin("consistency_check")
            found, notes = consistency.check(app, form.get("person_income"))
            for f in found:
                s.add(Flag(application_id=app_id, code=f["code"], source="consistency",
                           severity=f["severity"], evidence=f["evidence"]))
            log(s, "consistency_check", "code", "checked consistency", app_id, notes=notes,
                flags=[f["code"] for f in found])
            s.commit()
            finish("consistency_check")
        report(STEPS[4], "done", ", ".join(f.code for f in app.current_flags
                                           if f.source == "rule") or "no flags")
        report(STEPS[5], "done", ", ".join(f.code for f in app.current_flags
                                           if f.source == "consistency") or "consistent")

        # 6. Risk score
        if app.current_risk_score is None:
            begin("risk_scoring")
            report(STEPS[6], "running", "")
            model_input = dict(form)
            if model_input.get("loan_percent_income") is None:
                model_input["loan_percent_income"] = round(form["loan_amnt"]
                                                           / form["person_income"], 2)
            result = scorer.score(model_input)
            s.add(RiskScore(application_id=app_id, model_version=result["model_version"],
                            default_probability=result["default_probability"],
                            contributions=result["contributions"]))
            log(s, "risk_scoring", "model", "scored default risk", app_id,
                model_version=result["model_version"],
                default_probability=result["default_probability"],
                top_risk_drivers=result["top_risk_drivers"],
                loan_percent_income_used=model_input["loan_percent_income"])
            s.commit()
            finish("risk_score")
        score = app.current_risk_score
        report(STEPS[6], "done", f"probability {score.default_probability}")

        # The input snapshot: the shared facts both decision modes read (once per evaluation).
        if app.current_snapshot is None:
            begin("snapshot")
            build_snapshot(s, app, scorer)
            s.commit()
            finish("snapshot")
        flags = [{"code": f.code, "severity": f.severity, "source": f.source}
                 for f in app.current_flags]

        # 7-8. The decision step in the official mode, then output validation. Both modes read
        # only the snapshot (rule 20). The shadow mode runs later, after the case is in review
        # (shadow_decision), so it never delays a case.
        snap = app.current_snapshot
        mode = decision_mode()
        if not _ran(app, "decision", "decision recorded"):
            begin("decision")
            report(STEPS[7], "running", f"mode {mode}")
            res = decision.run(mode, s, app_id, snap.hash, snap.data, model=model,
                               use_llm=llm_problem(app) is None)
            log(s, "decision", "kev" if mode == "kev" else "model", "decision recorded", app_id,
                official=True, snapshot_hash=snap.hash, **res.record())
            if res.answer is not None:
                log(s, "output_validation", "code",
                    "validation passed" if not res.failures else "validation failed", app_id,
                    failures=res.failures, attempts=res.attempts, mode=mode)
            s.commit()
            finish("decision")
        recorded = _last(app, "decision", "decision recorded").details
        answer = recorded.get("answer")
        report(STEPS[7], "failed" if recorded.get("error") else "done",
               recorded.get("error") or f"{answer.get('recommendation')} (mode {recorded['mode']})")
        report(STEPS[8], "skipped" if answer is None else "failed" if recorded.get("failures")
               else "done", "no recommendation to validate" if answer is None
               else "; ".join(recorded["failures"]) or "passed")

        # 9. Gatekeeper and the recommendation rows (never a decision)
        if app.current_recommendation is None:
            begin("gatekeeper")
            official = _recommendation_row(app, recorded, flags, score, needs_review)
            s.add(official)
            log(s, "gatekeeper", "code", "marked for additional review" if official.review_reasons
                else "not marked", app_id, recommendation=official.recommendation,
                review_reasons=official.review_reasons, mode=official.mode)
            app.current_step = "officer_review"
            transition(s, app, "workflow_complete")
            if rerun:
                _log_rerun_changes(s, app, official.recommendation)
            s.commit()
            finish("gatekeeper")
            queue_priority.score_case(s, app)  # H5: Kev orders the queue (once per snapshot)
            s.commit()
            if settings.shadow_runs(app_id):  # true: every case; sample: every Nth by id
                queue_shadow(engine, app_id, snap.hash)
        elif app.status == "processing":  # everything was saved; only the hand-over was missing
            app.current_step = "officer_review"
            transition(s, app, "workflow_complete")
            s.commit()
        rec = app.current_recommendation
        report(STEPS[9], "done", "marked: " + ", ".join(rec.review_reasons)
               if rec.review_reasons else "not marked; goes to the officer")
        return WorkflowResult(app_id, app.status, llm_used=llm_problem(app) is None,
                              marked=rec.marked_for_additional_review,
                              review_reasons=list(rec.review_reasons), timings=timings,
                              steps_run=ran)


# ----------------------------------------------------------------------- shadow mode

def queue_shadow(engine, app_id: int, snapshot_hash: str) -> None:
    """Record the shadow decision as an event for the worker, after the case is in review. One
    event per case and snapshot (the event id), so a resume or a duplicate can't run it twice."""
    import events
    events.record(engine, f"shadow-{app_id}-{snapshot_hash[:20]}", "shadow_decision", "workflow",
                  {"application_id": app_id, "snapshot_hash": snapshot_hash},
                  application_id=app_id)


def shadow_decision(app_id: int, snapshot_hash: str, *, engine, model: Optional[str] = None,
                    use_llm: bool = True) -> str:
    """Run the other decision mode on the snapshot, as an unofficial record. Runs after the case
    is in review. A disagreement escalates a case that is still in_review (state machine,
    logged); a case already decided (or no longer in review) keeps its state, and the
    disagreement is recorded on the shadow record only. Returns what happened."""
    with Session(engine) as s:
        app = s.get(Application, app_id)
        snap = app.current_snapshot
        if snap is None or snap.hash != snapshot_hash:
            log(s, "shadow", "code", "shadow decision skipped: the snapshot changed", app_id,
                snapshot_hash=snapshot_hash)
            s.commit()
            return "skipped: snapshot changed"
        if any(r.official is False and r.snapshot_hash == snapshot_hash for r in app.recommendations):
            return "skipped: already recorded"
        official = app.current_recommendation
        mode = official.mode if official is not None and official.mode else decision_mode()
        other = "qwen" if mode == "kev" else "kev"
        res = decision.run(other, s, app_id, snap.hash, snap.data, model=model, use_llm=use_llm)
        log(s, "decision", "kev" if other == "kev" else "model", "shadow decision recorded",
            app_id, official=False, snapshot_hash=snap.hash, **res.record())
        flags = [{"code": f.code, "severity": f.severity, "source": f.source}
                 for f in app.current_flags]
        unofficial = _recommendation_row(app, res.record(), flags, app.current_risk_score,
                                         _extraction_needs_review(app), official=False)
        s.add(unofficial)
        outcome = "agree"
        recorded = _last(app, "decision", "decision recorded")
        official_answer = (recorded.details or {}).get("answer") if recorded else None
        if (official is not None and official_answer and res.answer
                and unofficial.recommendation != official.recommendation):
            disagree = f"MODES_DISAGREE:{mode}={official.recommendation},{other}={unofficial.recommendation}"
            unofficial.review_reasons = list(unofficial.review_reasons or []) + [disagree]
            if app.status == "in_review":
                official.review_reasons = list(official.review_reasons or []) + [disagree]
                official.marked_for_additional_review = True
                transition(s, app, "shadow_disagrees", reason=disagree)
                outcome = "escalated"
            else:
                log(s, "shadow", "code", "modes disagree: recorded on the shadow record only",
                    app_id, reason=disagree, state=app.status)
                outcome = f"disagreement recorded on the shadow record only (case {app.status})"
        elif res.answer is None:
            outcome = "no shadow answer: " + (res.error or "unknown")
        s.commit()
        return outcome


# ----------------------------------------------------------------------- recovery and re-runs

def interrupted_runs(session: Session, now=None) -> list[tuple[Application, Any]]:
    """Applications whose run stopped partway: status neither final nor in_review, and no audit
    activity for interrupted_after(). Returns (application, time of last activity)."""
    now = now or utcnow()
    out = []
    for app in session.scalars(select(Application).where(
            Application.status.in_(RUNNING_STATUSES))).all():
        last = max((a.created_at for a in app.audit_logs), default=app.created_at)
        if now - last >= interrupted_after():
            out.append((app, last))
    return sorted(out, key=lambda pair: pair[1])


def resume(app_id: int, officer: str, *, engine, scorer, model: Optional[str] = None,
           use_llm: bool = True, progress: Optional[Progress] = None) -> WorkflowResult:
    """Continue an interrupted run once, from the first step whose result is missing. The
    resumed part is a new run (its own run_id) of the same evaluation."""
    with _run(), Session(engine) as s:
        app = s.get(Application, app_id)
        log(s, "recovery", f"human:{officer}", "resume requested", app_id,
            current_step=app.current_step, status=app.status)
        s.commit()
        return continue_application(app_id, engine=engine, scorer=scorer, model=model,
                                    use_llm=use_llm, progress=progress)


def mark_stopped(app_id: int, officer: str, *, engine) -> None:
    with Session(engine) as s:
        app = s.get(Application, app_id)
        log(s, "recovery", f"human:{officer}", "marked as stopped", app_id, reason="INTERRUPTED",
            status_from=app.status, current_step=app.current_step)
        app.current_step = "interrupted"
        transition(s, app, "mark_stopped", f"human:{officer}", reason="INTERRUPTED")
        s.commit()


def rerun_checks(app_id: int, officer: str, *, engine, scorer, model: Optional[str] = None,
                 use_llm: bool = True, progress: Optional[Progress] = None) -> WorkflowResult:
    """Re-run steps 3 to 9 with the officer's corrected fields (no Document Reader). New results
    are added as new rows; the earlier rows stay for the record."""
    with _run(), Session(engine) as s:
        app = s.get(Application, app_id)
        if not can(app, "rerun_checks"):
            raise ValueError(f"Application #{app_id} is {app.status}; only applications waiting "
                             "for review can be re-checked.")
        rec = app.current_recommendation
        log(s, Application.RERUN_STEP, f"human:{officer}", Application.RERUN_STARTED, app_id,
            officer=officer, previous_flags=[f.code for f in app.current_flags],
            previous_recommendation=rec.recommendation if rec else None,
            previous_review_reasons=list(rec.review_reasons) if rec else [])
        app.current_step = "rerun"
        transition(s, app, "rerun_checks", f"human:{officer}")
        s.commit()
        return continue_application(app_id, engine=engine, scorer=scorer, model=model,
                                    use_llm=use_llm, progress=progress)


def new_run() -> str:
    from db import new_run_id
    return new_run_id()


def _log_rerun_changes(s: Session, app: Application, recommendation: str) -> None:
    start = app.run_start()
    before = set(start.details.get("previous_flags", []))
    after = {f.code for f in app.current_flags}
    log(s, Application.RERUN_STEP, "code", "re-run checks finished", app.id,
        officer=start.details.get("officer"), flags_removed=sorted(before - after),
        flags_added=sorted(after - before),
        recommendation_from=start.details.get("previous_recommendation"),
        recommendation_to=recommendation)

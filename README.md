# Loan Decision Support System

A prototype that helps a loan officer review loan applications. It reads the applicant's pay
stub and bank statement (text layer, then OCR, then a vision LLM only for what those can't
read), runs the financial calculations, rule and consistency checks in plain code, estimates the
probability of default with an Explainable Boosting Machine (EBM), and has a local judgment
model (Kev 4B) recommend approve, deny or refer from a hashed snapshot of those results. A
worker processes events and carries out approved actions (booking the loan, sending notices)
through an outbox with idempotency keys. Everything is stored in serverless SQLite databases
and shown in a Streamlit dashboard.

> **A loan officer always makes the final decision.** The system recommends; it never approves or
> denies a loan. Only an officer's action on the review page records a decision.

> Prototype built on a synthetic Kaggle dataset (`udaymalviya/bank-loan-data`) and generated
> sample documents. Results are not real-world accuracy claims.

---

## Screenshots

Add these images under `docs/` (not included yet):

| File | Shows |
|---|---|
| `docs/home.png` | Home page with the assistant panel |
| `docs/portfolio-insights.png` | Portfolio overview, Borrower insights tab |
| `docs/model-shapes.png` | Model page: calibration and a shape function |
| `docs/score-workflow.png` | Score an applicant: the workflow progress display |
| `docs/review-queue.png` | Officer review queue with recommendations and the waterfall |
| `docs/audit-log.png` | Audit log page |

## Features

- **Document Reader (extraction chain):** per document, the PDF text layer (pdfplumber), or
  OCR (RapidOCR, local) for scans and photos, feeds a parser that finds fields by their labels and
  positions; only fields still missing or failing validation go to the fallback: Qwen vision
  (`EXTRACTION_MODE=hybrid`) or the officer (`no_llm`). Each field records its method (`text`,
  `ocr`, `vision`, `officer`). Code validates every field and computes annual income.
- **Consistency checks** in code: stated vs documented income, deposits vs stated income, pay
  frequency vs the deposit pattern, and the employer named in the deposits vs the pay stub.
- **Input snapshot and case summary:** after the risk score, the shared facts of the run are
  stored and hashed; the decision step reads only their plain-text case summary.
- **Financial Calculator and rule checks** in plain code: loan-to-income, monthly payment,
  payment-to-income, and seven rules with thresholds from the dataset analysis.
- **Risk Scorer:** an EBM gives a default probability and each feature's contribution, shown as
  a waterfall from the baseline to the applicant's score.
- **Decision, Kev 4B (official):** a local judgment model answers typed questions on the case
  summary (recommendation, principal reasons, document consistency); code fills the explanation
  from a template and validates every number. Kev was 15 times faster than Qwen on the decision
  step, so it is the only official mode; Qwen on the case summary (Mode A) and the tool-calling
  Coordinator (A-tools) stay in the evaluation scripts.
- **Review Gatekeeper:** marks cases for additional review (critical flags, failed validation,
  unverified extraction, low confidence, Kev uncertain or unavailable).
  Every case goes to the officer.
- **Queue priority:** rule tiers first, then Kev's priority scores within a tier, then time
  waiting; rule order when Kev is down. One queue for page 4 and the Operations monitor.
- **Data questions in the assistant (`query_data`):** the model fills a query spec of enums;
  code builds parameterized SQL on a read-only connection and shows the reading, a table and a
  chart.
- **Tracing (optional):** local MLflow traces of every run, step, school-server, Kev and d1 call,
  chat tool call and outbox send, matched to the audit log by trace id; evaluation scripts
  log their results as MLflow runs.
- **Officer review queue:** recommendations, flags, documents with tamper check, extracted fields
  the officer can confirm or correct, **Re-run checks** after a correction, and the decision form.
- **Re-run checks:** after confirming or correcting an extracted field, the officer reruns steps
  3 to 9 with the corrected values (documents are not read again). New results are added and the
  earlier ones kept; the view says the results were recalculated, by whom, and what changed.
- **Model page:** ROC, calibration, score distribution, confusion matrix, shape functions,
  feature importance and the fairness report (interaction heatmaps appear only for a model with
  pair terms; the main model has none).
- **Borrower insights:** who borrows and who defaults, default rate across ordered groups and
  categories, loan size by purpose, and how many borrowers cross each rule limit.
- **Assistant chat panel** on every page: answers questions about the data, the model and the
  selected application with read-only tools; it can't make or change decisions.
- **Returning applicants** keep one applicant record across applications.
- **Events and a worker:** the dashboard only records events (new applications, decisions,
  interventions); a separate worker applies them and carries out approved actions.
- **Approvals before external actions:** booking a loan or sending a notice needs an officer's
  approval bound to the exact content and an expiry; large loans need a senior officer too.
- **Safe external actions:** an outbox with idempotency keys, lookup before retry, and escalation
  after repeated failures, against a simulated notice service and core banking system.
- **Operations page:** a monitor of the work waiting for people (colors from fixed thresholds,
  text markers, click-through to the matching cases), interventions (cancel, pause and resume
  sending, retry), and a run timeline of every step, call, event, approval and action.
- **Interrupted runs:** a run that stops partway (closed browser, crash, lost server) shows up
  on the review page with **Resume** (continue from the first missing step; finished steps are
  not redone) and **Mark as stopped**.
- **Audit log** of every action by code, model and officers, append-only (enforced by database
  triggers).

## Workflow

```mermaid
flowchart TD
  T(["Event: application_submitted<br/>page 3 or an inbox/ JSON file (webhook stand-in)"]):::human
  T --> W{{"Worker claims the event once<br/>duplicate event_id: counted, no effect"}}:::code
  W --> S1["1 · Completeness check<br/>CODE · start_application"]:::code
  S1 -->|"a document missing, or not PDF/PNG/JPG, or over 10 MB"| X1(["STOP · stopped_incomplete<br/>missing items listed"]):::endst
  S1 -->|"complete"| S2["2 · Document Reader: text layer (pdfplumber)<br/>or OCR (RapidOCR) → parser · CODE"]:::code
  S2 --> S3["3 · Extraction validation<br/>CODE · checks fields, computes annual income"]:::code
  S3 -->|"a required field missing or failing,<br/>EXTRACTION_MODE=hybrid and LLM answers"| V["Vision fallback for those fields<br/>LLM · JSON schema · thinking off · 1 retry"]:::llm
  V --> S3
  S3 -->|"still failing, or no_llm, or LLM down"| NR["field needs_review<br/>(the officer confirms or corrects)"]:::code
  NR --> DC
  S3 --> DC["3b · Document check<br/>d1 2B (local) · per page: type, name, quality<br/>CODE confirms each answer"]:::kev
  DC -->|"d1 doesn't answer"| DCS["check skipped, logged"]:::code
  DCS --> S4
  DC --> S4["4 · Financial Calculator<br/>CODE · run_calculations"]:::code
  S4 --> S5["5 · Rule checks + consistency checks<br/>CODE · check_rules, consistency.check"]:::code
  S5 --> S6["6 · Risk Scorer<br/>ML · EBM probability + contributions"]:::ml
  S6 --> SN["Input snapshot + case summary<br/>CODE · hashed; both modes read only this"]:::code
  SN --> S7["7 · Decision, mode B (official)<br/>KEV 4B · Q1 recommendation, Q2 reasons, Q3 consistency"]:::kev
  S7 -->|"Kev doesn't answer (timeout, 1 retry)"| KU["no recommendation, no Qwen backup<br/>refer · KEV_UNAVAILABLE"]:::code
  KU --> S9
  S7 --> S8["8 · Output validation<br/>CODE · schema, reason codes, every number, consistency"]:::code
  S8 --> S9["9 · Review Gatekeeper<br/>CODE · official recommendation row"]:::code
  S9 -->|"critical flag, failed validation, needs_review, low confidence,<br/>Kev uncertain (top two Q1 within 0.2) or unavailable"| MK["marked for additional review<br/>reasons listed"]:::code
  S9 --> PR["Queue priority · KEV (conflict, delay_risk)<br/>once per snapshot; rules if Kev is down"]:::kev
  MK --> S10
  ESC["escalated to a senior officer"]:::code --> S10
  PR --> S10["10 · Officer review · in_review<br/>HUMAN · sees the proposed action, evidence, rules, conflicts"]:::human
  S10 -->|"no decision within REVIEW_DEADLINE_HOURS"| ESC
  S10 -->|"corrects a field, then Re-run checks (event)"| S3
  S10 -->|"approve (event, bound to the content hash)"| AP{"loan above SECOND_APPROVAL_ABOVE<br/>or the officer disagrees?"}:::code
  AP -->|"yes"| SR["senior officer approves too<br/>HUMAN"]:::human
  AP -->|"no"| OB
  SR --> OB["Approval + outbox actions in one transaction<br/>book loan · approval notice"]:::code
  S10 -->|"deny + reason codes (event)"| DN["denied · no booking"]:::code
  DN -->|"officer approves the adverse action notice"| OB
  OB --> EX["Worker sends each action: re-checks the approval<br/>(not expired, hash matches), idempotency key"]:::code
  EX -->|"timeout or lost confirmation"| LK["unconfirmed → lookup(key) before any retry"]:::code
  LK --> EX
  EX -->|"failed RECEIVER_MAX_ATTEMPTS times"| FL(["failed · escalated · Retry (same key)"]):::endst
  EX -->|"approval expired before execution"| XP(["expired · back to the queue · nothing sent"]):::endst
  EX -->|"all actions confirmed"| DONE(["completed"]):::endst
  classDef code fill:#e6eef8,stroke:#2f5d8a,color:#1f4670
  classDef llm fill:#fdf0dc,stroke:#b07415,color:#5c3800
  classDef kev fill:#f3e8fb,stroke:#7b3fa6,color:#4f2470
  classDef ml fill:#e3f3ef,stroke:#2b7a68,color:#1d5c4f
  classDef human fill:#efe9f8,stroke:#6a4fa0,color:#4d327a
  classDef endst fill:#f8e7ea,stroke:#a33a52,color:#7d2235
```

Legend: blue = code, orange = LLM (school server), purple = Kev 4B (local), green = the EBM,
lilac = a person, red = an end state. Recovery of an
interrupted run (Resume, Mark as stopped) is described under "Run state and recovery".

**How the workflow is controlled.** Steps 1 to 9 run as a fixed sequence in code
(`workflow.continue_application`) inside the worker, and every branch above is an `if` in code
with the condition shown. No model chooses what to do next: Kev answers fixed, typed questions
about the snapshot; it can't skip a check,
reorder steps or change a result. Lending needs a predictable, auditable order: every application
passes the same checks in the same order, and the audit log shows exactly which ran. The
tool-calling Coordinator of Milestone 2, where the model picked tools, is kept only as the
evaluation variant A-tools (Part K).

**Branch conditions**

| Branch | Exact condition | Checked by | Outcome |
|---|---|---|---|
| Incomplete application | A required document is missing, or a file is not PDF/PNG/JPG by its signature, over 10 MB, or an unreadable PDF | `workflow.start_application`, `documents.save_document` | `stopped_incomplete`, missing items listed; nothing scored |
| LLM unavailable | `GET /api/tags` fails, or LLM calls are turned off | `llm.available`, `workflow.continue_application` | Only the vision fallback (step 2) is affected: unread fields stay `needs_review`; the official decision (Kev) still runs |
| Connection retry | Timeout or connection error on an LLM or Kev call | `llm.chat`, `kev.ask` | 1 retry; then `LLMError` or `KevUnavailable` (recorded) |
| Text layer or OCR | A PDF whose every page has at least 40 characters of text uses the text layer; anything else (a scan, a PNG or JPG) is OCR'd | `extraction._read_lines` | `method = text` or `ocr` |
| Vision fallback | After the parser, a required field is null or fails a step 3 check, `EXTRACTION_MODE=hybrid`, and the LLM answers | `extraction.extract_document` | Qwen vision reads the document; only the failing fields take its values (`method = vision`) |
| Vision retry | The vision reply has a fixable problem: invalid JSON, missing field, wrong type, pay period not in the list, non-ISO date, page out of range | `document_reader.fixable_problems` | 1 retry quoting the problems |
| Field needs review | A field still fails step 3 after the fallback, or `EXTRACTION_MODE=no_llm`, or the LLM is down | `document_reader.validate` | `needs_review` on the field ("left for the officer"); `EXTRACTION_NEEDS_REVIEW` at the gatekeeper |
| Consistency flag | Payroll deposits per month outside 55 to 125% of stated monthly income; payroll deposit count outside the range the pay frequency allows over the statement period; an employer named in the deposits differs from the pay stub's | `consistency.check` | `warning` flag, `source = consistency` |
| Document check | d1 answers at or above `DOC_CHECK_THRESHOLD` (0.7) and code confirms: wrong type and none of the slot's identifying fields found by the parser; another person's name and the form's name not in the text; cut off, blurry or a page missing and a field needing review | `doc_check.check` | `DOCUMENT_TYPE_MISMATCH` or `DOCUMENT_NAME_MISMATCH` (critical), `DOCUMENT_UNREADABLE` (warning); d1 and code disagreeing: `DOCUMENT_CHECK_DISAGREES` (warning). Never a rejection |
| d1 unavailable | `D1_BASE_URL` doesn't answer | `doc_check.check` | The check is skipped and logged; nothing else changes |
| Rule flags | The conditions in "Rules and thresholds" | `calculations.check_rules` | Warning or critical flags |
| Kev unavailable | `KEV_BASE_URL` doesn't answer, times out (`KEV_TIMEOUT_SECONDS`, 1 retry), returns an error, or misses an answer | `kev.ask`, `decision.run_kev` | No recommendation and no Qwen backup: `refer`, `KEV_UNAVAILABLE`; calculations, rules and score saved |
| Kev uncertain | The top two Q1 probabilities are within 0.2 | `decision.run_kev` | `KEV_UNCERTAIN:<gap>` at the gatekeeper |
| Validation failed | Schema or reason-code failure, a number not in the snapshot (or Kev's scores), approve with a critical flag or probability ≥ 0.5, or deny with no flags and probability < 0.2 (Mode A gets 1 retry on a schema or reason-code failure) | `validation.validate_recommendation` via `decision._validate` | Recommendation kept visible; `VALIDATION_FAILED: …` |
| Marked for review | Any critical flag, failed validation, a field needing review, confidence below 0.7, or Kev uncertain or unavailable | `validation.gatekeeper`, `workflow._recommendation_row` | `marked_for_additional_review`, reasons listed; always reviewed by the officer |
| Interrupted run | Status neither final nor `in_review`, and no audit row for 15 minutes | `workflow.interrupted_runs` | Listed on page 4 with Resume and Mark as stopped |
| Resume | Officer clicks Resume (name required) | `workflow.resume` | Continues once from the first missing step |
| Mark as stopped | Officer clicks Mark as stopped (name required) | `workflow.mark_stopped` | `stopped_incomplete`, reason `INTERRUPTED` |
| Re-run checks | Officer clicks Re-run checks after confirming or correcting a field (name required; status `in_review`) | `workflow.rerun_checks` | Steps 3 to 9 again; new rows added; changes logged |
| Officer decision | Approve; deny with at least one reason code; or request information | page 4 | `approved`, `denied` or `pending_applicant` |

**Steps**

| Step | Who | What happens |
|---|---|---|
| 1 Completeness check | Code | Required form fields, plus a pay stub and a bank statement that pass the type and size checks (PDF/PNG/JPG, ≤ 10 MB). Missing items stop the application as `stopped_incomplete`. |
| 2 Document Reader | Code, LLM only as a fallback | **Text layer** (pdfplumber, horizontal dark characters only, so the diagonal watermark is skipped) or, for scans and photos, **OCR** (RapidOCR with its bundled models, nothing downloaded; a slight tilt is straightened by the boxes' median angle). A parser finds each field by its labels (several wordings per field, for example "Gross pay", "Gross earnings") and by position (the value right of or under its label; the issuer's name as the largest heading), never by fixed coordinates. Fields still missing or failing step 3 go to the **fallback**: with `EXTRACTION_MODE=hybrid`, the vision model (page images, JSON schema, thinking off, **one retry** on a fixable problem) for those fields only; with `no_llm`, the officer. Bank statement transaction lines are kept for the consistency checks. |
| 3 Extraction validation | Code | Schema, types, plausible dates, page numbers, required fields. Computes annual income = gross pay × pay periods per year. Failures set `needs_review`. |
| 3b Document check | d1 (local), then code | Each document's pages go to d1 2B, one page per request, with three choice questions: the type (pay stub, bank statement, other), whose name it shows (the applicant's, another person's, none) and its quality (complete and readable, cut off, blurry or unreadable, a page missing). Code confirms each answer against the upload slot, the form and the extraction results (rule 25), and adds the document flags (see "The document check"). |
| 4 Financial Calculator | Code | Loan-to-income, monthly payment (36 months if no term), payment-to-income. |
| 5a Rule and consistency checks | Code | Seven rules (see below); `INCOME_MISMATCH` compares stated income with the pay stub. Consistency checks (`consistency.py`): deposits vs stated income, pay frequency vs deposit pattern, employer name across documents; `warning` flags with `source = consistency`. |
| 6 Risk Scorer | ML | The EBM's default probability and per-term contributions. |
| 6b Input snapshot | Code | The shared facts of the run (form, documents and fields, calculations, flags, risk score, limits) stored and hashed; `case_summary` renders them as the plain text both decision modes read. |
| 7 Decision (Kev 4B, mode B) | Kev | One request to the local Kev with typed questions on the case summary: Q1 the recommendation (choice approve, deny, refer), Q2 for each applicable reason (flag codes and top risk drivers) whether it is a principal reason for an adverse decision (0 to 1; the top 4 at or above 0.5 become the reason codes), Q3 whether the documents are consistent about income and about employment. One `kev_judgments` row per keyword. The explanation is a template filled by code. |
| 8 Output validation | Code | Schema, allowed reason codes, every number in the explanation traced to the snapshot (or Kev's scores), and consistency (no approve with a critical flag or probability ≥ 0.5; no deny with no flags and probability < 0.2). Failures keep the recommendation visible and mark the case `VALIDATION_FAILED`. |
| 9 Review Gatekeeper | Code | Writes the recommendation rows (`mode`, `official`, `snapshot_hash`), marks the case when any trigger applies, and hands it to the officer (`in_review`). Then Kev scores its queue priority once per snapshot (`conflict`, `delay_risk`; `conflict` reuses Q3 when present). |
| 10 Officer review | Human | Confirm or correct extracted fields (`verified_by_human`), optionally **Re-run checks** (steps 3 to 9 again with the corrected values, new rows added, old rows kept, changes logged), then approve, deny (reason codes required) or request information. The decision is recorded in `officer_reviews` and the audit log. |

If Kev is unavailable, the application is still saved with calculations, rule checks and the
risk score, recommended `refer`, and marked `KEV_UNAVAILABLE`; there is no Qwen backup. If the
school server is unavailable, only the vision fallback is skipped (fields stay `needs_review`).

| Recovery | Who | What happens |
|---|---|---|
| Interrupted run | Code | A run whose status is neither final nor `in_review` and has had no audit activity for 15 minutes (`INTERRUPTED_AFTER_MINUTES`) is listed under **Interrupted runs** on the review page. |
| Resume | Human, then code | The officer (name required) resumes it once: the workflow continues from the first step whose result is missing. |
| Mark as stopped | Human | The officer (name required) closes it as `stopped_incomplete` with reason `INTERRUPTED`. |

## Application states

Every status change goes through `state_machine.transition(app, event)`. An event that would
cause a transition the table doesn't allow is rejected, logged in `audit_log` ("transition
rejected"), and never applied. "Interrupted" is not a state: it is derived from a run stuck in
`submitted` or `processing` with no audit activity for `INTERRUPTED_AFTER_MINUTES`.

```mermaid
stateDiagram-v2
  direction TB
  [*] --> submitted: new-application event
  submitted --> stopped_incomplete: incomplete
  submitted --> processing: start_processing
  processing --> in_review: workflow_complete
  processing --> failed: workflow_failed
  processing --> stopped_incomplete: mark_stopped
  in_review --> escalated: review_deadline, officer_disagrees
  in_review --> approved: officer_approve
  in_review --> awaiting_second_approval: officer_approve_needs_second
  in_review --> denied: officer_deny
  in_review --> pending_applicant: request_info
  in_review --> processing: rerun_checks
  escalated --> approved: senior_approve
  escalated --> denied: senior_deny
  escalated --> pending_applicant: request_info
  escalated --> processing: rerun_checks
  escalated --> expired: approval_expired
  awaiting_second_approval --> approved: senior_approve
  awaiting_second_approval --> denied: senior_deny
  awaiting_second_approval --> escalated: review_deadline
  awaiting_second_approval --> expired: approval_expired
  approved --> actions_pending: actions_queued
  approved --> expired: approval_expired
  denied --> actions_pending: notice_approved
  actions_pending --> completed: all_confirmed
  actions_pending --> failed: action_failed
  actions_pending --> in_review: action_cancelled
  actions_pending --> expired: approval_expired
  failed --> actions_pending: retry_action
  failed --> processing: rerun_checks
  expired --> approved: officer_approve, senior_approve
  expired --> awaiting_second_approval: officer_approve_needs_second
  expired --> escalated: officer_disagrees
  expired --> denied: officer_deny, senior_deny
  expired --> pending_applicant: request_info
  completed --> [*]
  pending_applicant --> [*]
  stopped_incomplete --> [*]
  classDef wait fill:#efe9f8,stroke:#6a4fa0,color:#4d327a
  classDef bad fill:#f8e7ea,stroke:#a33a52,color:#7d2235
  classDef up fill:#fdf0dc,stroke:#b07415,color:#5c3800
  classDef good fill:#e3f3ef,stroke:#2b7a68,color:#1d5c4f
  class in_review,awaiting_second_approval,pending_applicant wait
  class failed,expired,stopped_incomplete bad
  class escalated up
  class completed good
```

Normal progress runs `submitted → processing → in_review → approved → actions_pending →
completed`. Purple states wait for a person, orange is an escalation to a senior officer, and red
states are failures or timeouts that need someone to act.

| State | Event | Next state | Condition |
|---|---|---|---|
| `submitted` | `incomplete` | `stopped_incomplete` | a required document is missing or rejected |
| `submitted` | `start_processing` | `processing` | the application is complete |
| `processing` | `workflow_complete` | `in_review` | steps 1 to 9 finished |
| `processing` | `workflow_failed` | `failed` | a step raised an error the workflow can't recover from |
| `processing` | `mark_stopped` | `stopped_incomplete` | an interrupted run is closed by an officer |
| `in_review` | `review_deadline` | `escalated` | waiting longer than REVIEW_DEADLINE_HOURS |
| `in_review` | `officer_approve` | `approved` | loan at or below SECOND_APPROVAL_ABOVE and the decision agrees with the recommendation (or it was refer) |
| `in_review` | `officer_approve_needs_second` | `awaiting_second_approval` | loan above SECOND_APPROVAL_ABOVE |
| `in_review` | `officer_disagrees` | `escalated` | the officer's decision differs from the official recommendation |
| `in_review` | `officer_deny` | `denied` | the officer denies (reason codes required) |
| `in_review` | `request_info` | `pending_applicant` | the officer asks the applicant for more information |
| `in_review` | `rerun_checks` | `processing` | an officer reruns steps 3 to 9 after a correction |
| `escalated` | `senior_approve` | `approved` | a senior officer approves |
| `escalated` | `senior_deny` | `denied` | a senior officer denies (reason codes required) |
| `escalated` | `request_info` | `pending_applicant` | a senior officer asks for more information |
| `escalated` | `rerun_checks` | `processing` | an officer reruns steps 3 to 9 after a correction |
| `escalated` | `approval_expired` | `expired` | an approval wasn't executed before it expired |
| `awaiting_second_approval` | `senior_approve` | `approved` | the senior officer approves too |
| `awaiting_second_approval` | `senior_deny` | `denied` | the senior officer refuses |
| `awaiting_second_approval` | `review_deadline` | `escalated` | no second approval within REVIEW_DEADLINE_HOURS |
| `awaiting_second_approval` | `approval_expired` | `expired` | the first approval expired before the second |
| `approved` | `actions_queued` | `actions_pending` | the approved actions are in the outbox |
| `approved` | `approval_expired` | `expired` | an approval wasn't executed before it expired |
| `denied` | `notice_approved` | `actions_pending` | the adverse action notice is approved |
| `actions_pending` | `all_confirmed` | `completed` | every outbox action of the case is confirmed |
| `actions_pending` | `action_failed` | `failed` | an action failed RECEIVER_MAX_ATTEMPTS times |
| `actions_pending` | `action_cancelled` | `in_review` | an officer cancels a pending action |
| `actions_pending` | `approval_expired` | `expired` | an approval wasn't executed before it expired |
| `failed` | `retry_action` | `actions_pending` | an officer retries a failed action |
| `failed` | `rerun_checks` | `processing` | an officer reruns the checks of a failed run |
| `expired` | `officer_approve` | `approved` | as from in_review |
| `expired` | `officer_approve_needs_second` | `awaiting_second_approval` | as from in_review |
| `expired` | `officer_disagrees` | `escalated` | as from in_review |
| `expired` | `officer_deny` | `denied` | as from in_review |
| `expired` | `senior_approve` | `approved` | a senior officer approves again |
| `expired` | `senior_deny` | `denied` | a senior officer denies |
| `expired` | `request_info` | `pending_applicant` | as from in_review |

## Run state and recovery

**What is carried between steps, and where.** Nothing is kept in memory between steps: each
step reads what earlier steps saved in the database and writes its own results there.

| Carried | Stored in |
|---|---|
| Form values the application was scored with | `audit_log` (the `intake` row's `form`) |
| Documents | files in `uploads/<application_id>/`; path, SHA-256 and page count in `documents` |
| Extracted fields and the computed annual income | `extracted_fields` (newest row per field is current) |
| Calculations, flags, risk score | `calculations`, `flags`, `risk_scores` |
| The input snapshot the decision reads | `snapshots` (data and hash) |
| The decision's answer and the validation result | `audit_log` (`decision recorded`, `output_validation`), Kev's scores in `kev_judgments` |
| Recommendation and review marking | `recommendations` |

**How progress and errors are tracked.** `applications.status` is `processing` while a run is in
progress and becomes `in_review` at the gatekeeper (or `stopped_incomplete` at step 1), always
through the state machine.
`applications.current_step` is saved as each step starts, so it shows where a run stopped. Every
step commits its results together with an `audit_log` row as soon as it finishes; every LLM
call, Kev request, tool call and failure (`LLM steps skipped`, `kev request` with its error,
`vision fallback`, `left for the officer`) is also an audit row, with the run's `run_id`.

**What happens when a run stops partway.** Steps that finished stay saved, with their files and
audit rows. A step that was cut off saves nothing (its results and audit rows are written in one
transaction), so it runs again in full on Resume. The Document Reader commits one document at a
time. `workflow.continue_application()` checks each step against the current run (saved rows and
audit rows) and runs only the missing ones; the same function serves a fresh run, a Resume and a
Re-run after a correction. If a resumed run is interrupted again, it shows as interrupted again;
Resume never loops on its own.


## Events and the worker

The dashboard never performs an external action or starts a process: it only records
**events**. Workers, started and watched by the supervisor (`python run.py`), apply them. Event
sources:

| Source | Event | How it arrives |
|---|---|---|
| New application | `application_submitted` | A JSON file plus its documents dropped into `inbox/` (a simulated webhook; the file carries an `event_id`), page 3's form, which stores the uploads and records the event, or page 3's bulk intake (below) |
| Reviewer | `review_decision`, `notice_approval`, `rerun_checks`, `resume_run`, `mark_stopped` | Page 4 |
| Operations | `cancel_action`, `retry_action`, `pause_sending`, `resume_sending` | The Operations page |
| Timers | `review_deadline`, `approval_expired` | Checked by the worker every cycle |
| Receiver | `receiver_confirmation` | Recorded when the receiver confirms an action (directly or by lookup) |
| Worker controls | `workers_limit`, `workers_pause`, `workers_resume`, `workers_selected` | The Operations page, page 3's worker selector, or `python workers.py`; applied by the supervisor |

Each worker cycle reclaims events stuck in `processing` (a worker that was killed), picks up inbox
files (moving them to `inbox/processed/`), fires due timers, applies pending events one at a
time, then sends due outbox actions. `python worker.py --once` processes everything pending and
exits.

- **Claiming:** one `UPDATE … WHERE status = 'pending' … RETURNING` takes the oldest pending
  event, so two workers can never process the same event.
- **Duplicates:** `event_id` is unique. A second event with an existing id is counted
  (`duplicates`, `last_duplicate_at`, an audit row) and has no other effect. Timer events have
  deterministic ids, so a timer fires once however many cycles see it.
- **Late or unexpected events** (a decision for a case already decided, a deadline for a case
  that moved on) are rejected by the state machine and logged; the event ends `rejected` with the
  reason.
- **A worker killed mid-event:** the event stays `processing` and is reclaimed after
  `EVENT_CLAIM_TIMEOUT_MINUTES` (or released at once when the supervisor stops a busy worker on
  Ctrl+C). A new-application event finds the application it already created
  (`applications.source_event_id`) and continues it from its first missing step, so nothing is
  created or done twice.

### Workers

- **One permanent worker** (`worker-main`) handles everything that isn't processing an
  application: timers (review deadlines, approval expiries), the inbox, the outbox, reviewer
  decisions, approvals and Operations controls. It always runs while the system runs, and the
  supervisor restarts it if it stops.
- **Application workers start on demand.** Application events (`application_submitted`,
  `rerun_checks`, `resume_run`) are taken only by application workers. When one is waiting and
  fewer application workers run than the limit, the supervisor starts one (`worker-1`,
  `worker-2`, …). A worker takes the next waiting application when it finishes one, and exits when
  none is left. So there is one worker per application in progress, never more than the limit,
  and none idle; beyond the limit, applications wait and are claimed in order. Each worker's id
  starts its log lines and is stored on the events it claims (`events.worker_id`).
- **The limit** (`WORKERS_LIMIT=auto`) comes from the resources measured at startup
  (`resources.py`):

  | Term | Formula | Why |
  |---|---|---|
  | CPU | cores − 2; (cores − 2) ÷ 2 without a GPU | 2 cores stay free for Streamlit, the supervisor and the local model servers' threads; without a GPU, Kev and d1 compute on the CPU too |
  | Memory | (available memory − 1 GB) ÷ memory per application worker | 1 GB stays free for Streamlit (about 0.1 GB measured) and the system; memory per worker is the peak measured on a running application worker, 0.5 GB until then |
  | GPU | read with `nvidia-smi` (name, total and free memory) | It counts through the CPU term only: application workers don't use the GPU, they queue requests to Kev and d1, which hold their models in GPU memory |
  | Limit | max(1, min(CPU, memory)) | |

  A whole number in `WORKERS_LIMIT` replaces the formula; the Operations page and `python
  workers.py limit N` change it while the system runs. On the development computer (32 logical
  cores, 15.6 GB, RTX 4070 Laptop GPU) about 1 GB of memory was free while Kev, d1 and the other
  programs ran, so the automatic limit was 1.
- **The suggested number of workers** (shown on page 3 and the Operations page, and the default
  of page 3's selector) is
  `suggested = max(1, min(limit − 1, floor(kev_slots ÷ kev_share)))`, 1 when the limit is 1.
  `kev_slots` is how many requests Kev serves at once (`total_slots` from `/props`; 4 here);
  `kev_share` is the median share of an application's worker time spent waiting for Kev, from the
  step timings in `audit_log` (before any run, from the newest `cost_model.json` with
  per-application rows: 0.85 on 2026-11-30). With s slots and each application waiting a share k
  for Kev, about s ÷ k workers keep Kev's slots busy; past that number extra workers mostly wait
  for Kev. The reason is shown with it, for example "2 workers: Kev answers 4 requests at a time
  and takes about 85% of each application's time (capped at the limit 3 minus 1)".
- **Controls**: the Operations page's "Workers" section (the permanent worker and each
  application worker with its id, pid, application and start time; the resources found; the auto
  limit, the suggested number with its reason and the current limit; change the limit, pause or
  resume starting new application workers) and `python workers.py` record control events (rule
  16), which the supervisor applies within a second. Lowering the limit or pausing never stops a
  worker mid-application: running workers finish their application, and no new one starts beyond
  the limit.
- **Several workers on SQLite.** Claiming stays one `UPDATE … WHERE status = 'pending'`; every
  write is a short transaction. Tested with the five `test_profiles/doc_check/` applications and
  2 workers: every event processed exactly once (one attempt each, one application per event), no
  "database is locked" error, and the same statuses, recommendations and flags as a run with 1
  worker.

### Bulk intake (page 3)

A "Bulk intake" tab on page 3 submits many applications at once:
- **Upload** a zip, or several files at once, holding application sets in the inbox format (one
  JSON per application with `event_id`, the intake form and which file goes in each document
  slot, plus its documents; `test_profiles/doc_check/` is an example).
- **Staged queue:** every set appears in a table before anything is processed: applicant name,
  its two documents, and the step 1 checks (required form fields, both documents present,
  PDF/PNG/JPG by signature, at most 10 MB). An invalid set shows the reason and is never
  submitted; an `event_id` already used shows as a duplicate. Staging creates no application and
  no event: sets wait in `staged_applications` and `staging/` (git-ignored) until they are
  started or removed, one at a time or all at once.
- **Workers for the run:** a selector from 1 to the current limit, set to the suggested number by
  default, with its reason; changing it records a control event.
- **Start processing** records one `application_submitted` event per valid set (each with
  `max_workers`, the number selected), and the supervisor runs them with at most that many
  application workers. The documents are then stored like any upload (`uploads/<id>/`, with
  their hash); the staged row stays, marked submitted, with the application id, and the staged
  files stay until the batch is cleared. Uploading a started set again shows it as a duplicate.
- **Run again** (one row or the whole batch) submits the same sets again as new runs: event id
  `<event_id>-run<N>`, a new application each, the run number shown in the queue. Earlier runs and
  their results stay as they are, so runs can be compared. **Clear batch** deletes the staged
  files and rows, never applications.
- **Progress:** the same table shows each application's status as it moves (waiting,
  processing, in review, stopped incomplete, failed), with "Open case" for page 4 and a summary
  line (done, in progress, waiting, failed).

## Human oversight

**Oversight by action**

| Action | What it affects | Stakes | Reversible? | Oversight approach |
|---|---|---|---|---|
| Extraction, calculations and scoring | Facts stored for the case | Medium: a wrong fact can mislead the review | Yes: an officer corrects a field and re-runs the checks | Later audit (every value, method and page is stored; the officer reviews them on page 4) |
| The recommendation | A suggestion shown to the officer | Medium: it can anchor the officer | Yes: it is never executed | Approval before execution (no recommendation is ever acted on without an officer's decision) |
| Field corrections | The stored value of a field | Medium | Yes: the old value is in the audit log | Later audit (`human:<name>` audit row with old and new value) |
| Re-run checks | New calculations, flags, score and recommendation | Low: old rows are kept | Yes | Later audit (run id and changes logged) |
| Sending the decision notice | A letter to the applicant | High: an outside party receives it | No | **Approval before execution**: the officer approves the exact notice text; the worker re-checks the approval when sending |
| Booking the loan | The core banking system | High: money is committed | No (not from this system) | **Approval before execution**, plus a senior officer's approval above `SECOND_APPROVAL_ABOVE` |
| Sending and retrying external actions | The two outside systems | High | No | **Monitoring with intervention**: watched on the Operations page (monitor table, outbox table); controls: Cancel a pending action, Pause and Resume sending, Retry a failed action |
| LLM and Kev calls | Text and scores inside the system | Low to medium | Yes | Later audit (every call is an audit row with model, tokens, duration, attempt; the run timeline shows them) |
| Chat questions | An answer on screen | Low: read-only tools | Yes | No human review (answers are labelled; numbers are checked by code and a failed check is shown as a warning) |
| Configuration changes | Thresholds, deadlines, modes in `.env` | High: they change every case | Yes (edit `.env` back) | Later audit (the settings are in `.env`; `RULES` thresholds change only with the owner's approval) |

**Roles and escalation.** There are two roles, **loan officer** and **senior officer**, chosen
with the name on the review page (real sign-in and authentication are planned, not built). A
case goes to the senior officer when:
- the loan amount is above `SECOND_APPROVAL_ABOVE` (it waits in `awaiting_second_approval` until
  the senior officer approves too);
- the officer's decision differs from the official recommendation (approve against a deny, or
  deny against an approve; `refer` leaves the decision open);
- the review deadline (`REVIEW_DEADLINE_HOURS`) passes.

A loan officer can't decide an escalated case; such an event is rejected.

**What the reviewer sees** (page 4, for the selected case): the **proposed action** (for example
"Book loan of $9,000 in core banking and send the approval notice to …"), the supporting
evidence (calculations, flags, risk score and waterfall, the recommendation and its explanation),
the **applicable rule** for each flag, any **conflict** (recommendation vs officer, inconsistent
documents, modes disagreeing, an expired approval), and the full notice text generated from a
template.

**Approvals.** An approval row (`approvals`) is bound to the action, the target, a **content
hash** (of the notice text, the loan payload and the snapshot hash) and an expiry
(`APPROVAL_EXPIRY_HOURS`). Approving writes the approvals and the outbox actions in one
transaction. After a denial nothing is booked; the adverse action notice, with the top reason
codes, needs its own approval before it is sent. An unreviewed case is escalated at the review
deadline; an approval not executed before it expires becomes expired and the case returns to the
queue (`expired`). A re-run that changes the snapshot changes the content hash, so earlier
approvals can no longer be executed.

**Worked example** (sample S06, from a test run on a database copy). The recommendation was
**approve** (probability of default 0.0238, no flags, validation passed). The reviewer saw:
- Proposed action: *Book loan of $9,000 in core banking and send the approval notice to Riley
  Larsen (sample S06)*: a booking of $9,000.00 at 10.59% for 36 months (term not given, so 36
  assumed), monthly payment $292.90, and this notice:

  ```text
  SAMPLE NOTICE - NOT A REAL DOCUMENT

  Dear Riley Larsen (sample S06),

  Your loan application #1 has been approved.
  Amount: $9,000.00 (EDUCATION)
  Interest rate: 10.59% per year
  Term: 36 months
  Estimated monthly payment: $292.90
  ```
- What the approval by "Ann Officer" (loan officer) authorized: two approval rows, `book_loan`
  → `core_banking` and `send_notice` → `notice_service`, both with content hash
  `622e218428c1e668…` (covering this notice text, the booking payload and snapshot
  `90f2cf4a5c7e8c05…`), expiring 72 hours later. The worker re-checked both before sending,
  booked the loan with idempotency key `app1:book_loan:622e218428c1e6684e2b`, sent the notice,
  and the case became `completed`. Had the facts changed before sending, the hash would no longer
  match and nothing would have been sent.

## External actions and safe retries

Approved actions go to the **outbox** (`outbox`), each with a unique **idempotency key** built
from the case, the action and the content hash. The worker sends due actions:

1. It re-checks the approval at execution time (rule 17): it must exist, be approved, not be
   expired or invalidated, carry a content hash equal to what the case proposes now, and (above
   the amount limit) include a senior officer's approval. Otherwise the action is not executed,
   the approval is invalidated, and the reason is logged.
2. It marks the action `sending` and commits **before** calling the receiver, so a crash from that
   point on leaves a record that the send may have happened.
3. On success it is `confirmed`, and a `receiver_confirmation` event is recorded.

- **Duplicate events:** a repeated event id is counted and ignored; a repeated approval of the
  same content produces the same idempotency key, which is already in the outbox, so nothing new
  is queued; the receiver itself returns the original result for a key it has seen.
- **Late and unexpected events** are rejected through the state machine and logged.
- **Safe retries:** a send that fails (the receiver refuses) is retried with the same key after a
  growing delay (`RECEIVER_RETRY_DELAY_SECONDS`, doubling), at most `RECEIVER_MAX_ATTEMPTS`
  times; then the action is `failed`, the case moves to `failed`, and it appears at the top of
  the queue for a senior officer, who can Retry it (same key, so no double effect).
- **Action may have succeeded but the confirmation was lost:** a timeout (or an action left in
  `sending` by a killed worker) is marked `unconfirmed`. Before any retry the worker asks the
  receiver `lookup(key)`. If the receiver has it, the action is `confirmed` with no second send;
  if not, it is sent again with the same key. Either way the effect happens exactly once.

When every action of a case is confirmed, the case moves to `completed`.

## Operations page

Page 6 (**Operations**) is where the work waiting for people is monitored and where an operator
intervenes. Everything on it is read from the database; interventions are recorded as events
for the worker (rule 16).

**Monitor table** (top of the page, refreshes every 5 seconds). Rows are the kinds of work
waiting for a person, plus a total: review recommendation, confirm extracted field, senior
approval, approval expiring, failed external action. Columns: Open, Overdue, Due soon (due in
less than `DUE_SOON_HOURS`), Oldest waiting (h), Median waiting (h), Done today, Failed, and
Needs attention (Kev priority scores at or above `KEV_ATTENTION_THRESHOLD`; hidden until Kev
scores exist). Every value is a count or a time computed by `monitor.py`.

Cell colors show importance, not size, from fixed thresholds in code:

| Column | Amber | Red |
|---|---|---|
| Overdue | | > 0 |
| Due soon | > 0 | |
| Oldest waiting (h) | at `WAITING_WARN_SHARE` (0.75) of the review deadline | at the review deadline |
| Failed | | > 0 |
| Needs attention | > 0 | |
| Open, Median waiting, Done today | neutral | neutral |

Every colored cell also carries a text marker ("!" or "overdue"), so color is never the only
signal; numbers are right-aligned with tabular figures. Clicking a cell lists only the cases it
counts (clicking a row name lists all of the row's cases), in the queue order, with the action
needed, why, due in, waiting, recommendation and role; the list says "ordered by Kev" or
"ordered by rules". Clicking a case opens it on page 4, whose queue uses the same order: there is
one queue.

**Interventions** (each needs a name, is recorded as an event and gets an audit row when the
worker applies it): **Cancel** a pending outbox action before it is sent (the case returns to
review); **Pause / Resume sending** (while paused no outbox action is sent; events are still
recorded); **Retry** a failed action (same idempotency key, so no double effect). The page also
shows queue age, cases past the deadline, escalations, pending and failed events, outbox actions
by status, duplicates detected, the receiver's effects, and recent errors.

**Review time and chat cost** (`operating_cost.py`, read only from `audit_log`). The live median
review time runs from the "opened case" row page 4 writes to that case's next officer decision,
one value per decision; reviews over 60 minutes are ignored (a case left open is not a review).
Next to it, the officer cost per case, review minutes × wage / 60, at the BLS median wage for loan
officers ($36.87 an hour, May 2025). The chat cost this month adds up the assistant's logged input
and output tokens for the calendar month (UTC) at the lowest and highest OpenRouter provider price
for the same model (`eval/prices/`), the same prices as `docs/production.md`. The school server
itself costs nothing per call.

**Fairness of waiting** (on the Model page, next to the model's fairness report). The median hours
from entering the review queue to the first officer decision (or until now), by applicant gender
and age band. A group is shown from 100 cases; a smaller group shows its count and "(fewer than
100 cases)". The intake form collects no gender or age, so applications entered through the
dashboard or the inbox show as "not recorded"; at sample volume that is the only group, and no
median is shown. Gender and age are never given to Kev or the risk model. The view was tested on a
database copy with 600 generated waiting cases whose gender and age come from `historical_loans`
rows and whose waits are spread over 0 to 96 hours (twice the review deadline): female (283) and
male (317), and the age bands under 25 (215) and 25 to 34 (312), show medians; 35 to 49 (67) and
50+ (6) are dropped ([screenshot](docs/fairness_of_waiting_test.png)). The test also found and
fixed a display bug: a dropped group showed "nan" instead of "(fewer than 100 cases)".

![Fairness of waiting, test on a database copy with 600 generated cases](docs/fairness_of_waiting_test.png)

**Run timeline.** Choose an application and one of its runs (or all runs, with the restarts
between them): every step (start, end, duration, status), every LLM and Kev call (purpose,
model, duration, input and output tokens, attempt, error), events (received, processed,
duplicate or rejected), state transitions with the event that caused them, approvals (who, role,
decision, content hash, expiry, used or expired), and outbox actions with their attempts and
lookups, as a table and a horizontal chart (bars for durations, markers for events and
decisions; failures red, escalations orange). It is read only from existing records:
`step finished` audit rows (added in this phase) give step start and end.

The timelines of two Milestone 3 test cases, exported by `eval/run_m3_cases.py`:

- **Lost confirmation** ([full run](docs/timeline_lost_confirmation.png),
  [review and execution](docs/timeline_lost_confirmation_actions.png)): the booking is sent,
  the confirmation is lost (red marker), the worker is killed and restarted, looks the key up,
  finds the booking and confirms it; the case completes with one loan.
- **Pending review survives a restart** ([full run](docs/timeline_pending_review_restart.png),
  [review and execution](docs/timeline_pending_review_restart_actions.png)): the case waits in
  review, the worker and the dashboard are stopped and started again (restart markers), and the
  approval made afterwards executes once.

![Run timeline of the lost confirmation case, review and execution](docs/timeline_lost_confirmation_actions.png)

## Decision modes, Kev and the assistant's tools

Both decision modes start from the same **input snapshot** (`snapshots`): the run's form values,
document fields with their extraction method, calculations, rule and consistency flags, and the
risk score with its contributions, stored as JSON with a SHA-256 hash after the EBM score.
`case_summary(snapshot)` renders it as plain text with every value next to its limit; that text
is all either mode receives (rule 20), and every recommendation row stores the snapshot hash it
came from.

```mermaid
sequenceDiagram
  autonumber
  participant W as Worker (code)
  participant S as Snapshot (loans.db)
  participant K as Kev 4B (local, KEV_BASE_URL)
  participant Q as Qwen (school server)
  participant V as Validation + gatekeeper (code)
  W->>S: Build the snapshot after the risk score (hash)
  W->>K: POST /v1/systemone: case summary + typed questions<br/>Q1 rec (choice), Q2 reason_<CODE> (0..1), Q3 consistent_income, consistent_employment
  K-->>W: Probabilities and scores (no text)
  W->>S: kev_judgments (one row per keyword) and an audit row (actor kev)
  W->>W: Recommendation = Q1 choice, reason codes = Q2 at or above 0.5 (top 4),<br/>explanation = template filled by code
  W->>V: Every number checked against the snapshot, plus the consistency rules
  V->>S: recommendations (mode, official, snapshot_hash) and the marked reasons
  alt Kev doesn't answer
    W->>S: refer, KEV_UNAVAILABLE (no Qwen backup)
  end
  W->>K: Queue priority: conflict, delay_risk (once per snapshot)
```

**Mode B, Kev 4B (the only official mode).** Kev is a 4-billion-parameter judgment model served
by llama.cpp on the team's computer (`ggml-org/Kev-4B-GGUF:Q8_0`). Its request format was read
from the running service: `/health` answers `{"status":"ok"}`, `/v1/models` lists the model with
output modality "decisions", there is no `/openapi.json` or `/docs`, and `POST /v1/systemone`
takes `{"state": …, "questions": {name: {"type": "choice", "instructions", "criteria":
{option: text}} | {"type": "noul", "instructions"}}}` and returns probabilities (choice) or a
0-to-1 score (noul) per question, plus `usage.input_tokens`. Kev produces no text and no numbers
that feed a calculation; its scores choose the recommendation, rank the reason codes and order
the queue. If the top two Q1 probabilities are within 0.2, the gatekeeper marks the case
`KEV_UNCERTAIN`. The `kev_scores_wide` view turns the keywords into columns, one row per
application (its latest snapshot); a new keyword becomes a new column with no table change. Page 4
shows a case's scores from that view (amber with "!" where a score asks for attention).

**Mode A, Qwen with the case summary (evaluation only).** One `llm.chat` call,
thinking on, no tools, a JSON schema with consistency findings (each citing snapshot field
paths from an enum), recommendation, ranked reason codes (an enum of the snapshot's flag codes,
model drivers and general reasons), explanation and confidence; one retry on a schema or
reason-code failure. **A-tools** (evaluation only): the Milestone 2 tool-calling Coordinator,
whose five tools (`get_application`, `run_calculations`, `check_rules`,
`get_consistency_checks`, `score_risk`) now read the snapshot. Both stay in the evaluation
scripts (Part K); neither is ever official. Why Kev is the only official mode: the speed test
(below, and the design decision records).

**The document check (d1 2B).** d1 is a 2-billion-parameter decision model with image input,
served by llama.cpp on the team's computer (`LiquidAI/d1-2B-GGUF:Q8_0`, `D1_BASE_URL`, started by
`run.py` with `D1_COMMAND`). Its request format was read from the running service, as for Kev: no
`/openapi.json` or `/docs`; `/v1/models` lists input modalities text, image and video and output
modality "decisions"; `POST /v1/systemone` takes `{"state", "images": [data URI], "questions"}` and
answers each `choice` question with the choice, its probabilities and a confidence. Two images in
one request exceed the server's batch (HTTP 500), so each page is a request of its own and code
combines the pages (type from page 1; another person's name only if no page shows the applicant;
quality: the first page with a problem). Only choice questions are used. After extraction and
before the rules, each document gets three questions on each page with the state "Uploaded as the
pay stub for <full_name>.", and code confirms (rule 25):

| Flag | Severity | Confirmed when |
|---|---|---|
| `DOCUMENT_TYPE_MISMATCH` | critical | d1's type differs from the upload slot and the text or OCR parser found none of the slot's identifying fields (pay stub: gross pay, pay date; bank statement: statement period, opening and closing balance). The parser's own result counts, before any vision fallback, which could otherwise read pay-stub fields off another document |
| `DOCUMENT_NAME_MISMATCH` | critical | d1 says another person's name and the form's `full_name` isn't in the document's text (text layer or OCR; case, spacing and punctuation ignored) |
| `DOCUMENT_UNREADABLE` | warning | d1 says cut off, blurry or a page missing and at least one of the document's fields needs review after extraction; the flag says which ("pay stub: cut off") |
| `DOCUMENT_CHECK_DISAGREES` | warning | d1 reports a problem code doesn't confirm, or code finds one d1 doesn't; the officer sees both. Missing fields on a document of the wrong type are explained by the type, not counted twice |

A d1 answer counts only at or above `DOC_CHECK_THRESHOLD` (0.7). What code can't confirm is a
warning for the officer, never a rejection. The four codes are reason codes like the others, with
plain texts for the officer (page 4's evidence shows each flag's rule and d1's and code's findings)
and for notices ("A document you uploaded belongs to someone else."). Every d1 request has an audit
row (actor `d1`, its answers, tokens and seconds; never the image). When d1 doesn't answer, the
check is skipped and logged; nothing else changes.

Tested on the five applications of `test_profiles/doc_check/` through the bulk intake (2 workers):
every slot's flags matched the expected ones (T1 none; T2 bank statement in the pay stub slot:
`DOCUMENT_TYPE_MISMATCH`, d1 "bank statement" 0.94; T3 another person's pay stub:
`DOCUMENT_NAME_MISMATCH`, d1 "another person" 0.995; T4 a cut-off photo: `DOCUMENT_UNREADABLE`, d1
"cut off" 0.78, gross pay needing review; T5 an electricity bill as the bank statement:
`DOCUMENT_TYPE_MISMATCH`, d1 "other" 0.82), at a median 4.7 s of d1 time per document with two
workers sharing it. On all 50 documents of S01 to S25 (all correct) there was no document flag:
no false alarm. d1 took a median 2.4 s per document there (one page 2.4 s, two pages 4.8 s).

**Kev's safeguards.** Kev's recommendation is checked by code and never decides: a case is marked
for additional review when Kev is uncertain (`KEV_UNCERTAIN`, top two Q1 probabilities within 0.2)
or unavailable (`KEV_UNAVAILABLE`, recommended `refer`), when any critical flag is set, and when
output validation fails; every case, marked or not, goes to the officer, who decides.

**Queue priority (H5).** Separate from the decision: rule tiers first (1 "Act now": failed
external actions, approvals expiring within `DUE_SOON_HOURS`, overdue cases; 2 "Escalated";
3 "Review"), then within a tier Kev's stored priority scores (`conflict`, `delay_risk`; `conflict`
reuses Mode B's consistency scores for the same snapshot, `1 - min(consistent_income,
consistent_employment)`, and logs it), then time waiting. Each full review deadline of waiting
adds 1 to the score (aging), and an overdue case is tier 1. Scores are asked once when a case
enters the queue and again only when its snapshot changes; showing the queue never calls Kev.
If any waiting case has no score (Kev down), the whole queue is "ordered by rules" (critical
flags, then time waiting). Kev never receives gender or age (the summary doesn't contain them).

**The chat panel.** The assistant sits in a panel on the right of every page; it stays in view
while the page scrolls, and the conversation is kept when the user changes page (Streamlit's
session state is shared across the pages of one browser session).

- **Model chips:** above the input, one chip per school-server model that can use tools, found
  from the server itself: each model in `/api/tags`, its `capabilities` from `/api/show`
  (`tools`); a model that reports no capabilities counts only if one test tool call returns a
  valid call; embedding models are skipped. The result is cached with its date
  (`.run/chat_models.json`) and refreshed at startup. Each chip is a short uppercase label in its
  own color with a thin border of that color; the selected one is filled. A dot marks models
  loaded on the server right now (`/api/ps`). The default is `qwen3.5:35b`; the choice applies to
  the chat and the review tool only (the vision fallback stays on Qwen). Thinking is requested
  only from models that report the `thinking` capability. Every chat call logs the model used.
- **Model loading:** while the chosen model isn't loaded on the server, the panel says "Model
  loading on the school server…" instead of appearing frozen.
- **Tools at the same time:** when the model asks for several tools in one turn, they run at the
  same time, each with its own database session and a 30-second timeout; the results go back in
  the order the model asked, and the limit of 6 tool calls per question stays. Tested with a
  question that needs `get_recommendation` and `score_risk`: their runs overlapped when
  concurrent and didn't when sequential, and the answer was the same.
- **Tools used:** under each answer, the model that answered and each tool it used: its name,
  what it was asked (shortened), how long it took, and whether it succeeded.
- **Identifiers in Courier New:** application, event, run, worker and trace ids, snapshot and
  content hashes, idempotency keys and sample ids show in Courier New: inline as code, and in the
  read-only tables that list them (bulk intake, workers, approvals, outbox, receiver, recent
  errors, run timeline), which render as HTML for that reason. Tables you select rows in (the
  monitor's case list, page 4's queue) and the audit log stay interactive grids, drawn in one font.

**Assistant chat tools** (the panel on every page)

| Tool | Returns |
|---|---|
| `get_application` | Form data, loan request, earlier applications, documents with extracted fields |
| `get_recommendation` | The stored recommendation, validation result and review reasons |
| `score_risk` | The stored risk score, contributions and drivers |
| `query_data` | Counts, rates, averages, sums, minimums, maximums and shares from the database, from a query spec the model fills (below) |
| `explain_feature` | The shape-function summary for one model feature, from the model's `.json` |
| `get_rules` | The `RULES` thresholds and what each flag means |
| `create_review` | A review of the whole system's progress for a period (`today`, `week`, `month`, `all`), saved as a file the officer opens and downloads under the answer (see "The review tool") |

**The review tool** (`create_review`, `reports.py`). Asked in the chat ("create a review for this
week"), it saves `reports/review_<period>_<timestamp>.html` (git-ignored) with an audit row, and the
chat shows "Open the review" and a download button under the answer. **Code computes every fact**
(rule 26): applications by status; median processing time (submitted to recommendation) and
median review time (opened to decision); escalations; approvals executed and expired; outbox
failures and retries; Kev's recommendations and how often officers agreed (first decisions on
approve and deny recommendations); events waiting; model cost (logged tokens × the OpenRouter
provider range in `eval/prices/`); and officer cost (decisions × the 10-minute estimate of
`docs/production.md` × the BLS wage). Gender appears only in groups of at least 100. The chat model
(Qwen by default, or the chip chosen) writes only the text around the facts table; every number
in that text must be in the facts (one retry quoting the stray numbers, then the text is marked).
Tested on the nine Milestone 3 case databases: every fact equal to an independent query on the
copy, and every number in the text found in the facts.

**`query_data`: the model never writes SQL (rule 22).** The model fills a JSON spec whose
fields are enums: `source` (historical_loans, applications, recommendations, flags,
officer_reviews, approvals, outbox, risk_scores, audit_log), `metric` (count, default_rate,
average, sum, min, max, share) with a numeric `metric_column`, up to two `group_by` columns,
`filters` (column, op, value) and `chart` (bar, line, pie, none). `query.py` checks the spec
against the allowed columns of the source, builds parameterized SQL with SQLAlchemy Core, and
runs it on a read-only connection (SQLite `mode=ro`) with a 200-row limit and a 5-second time
limit. Never queryable: document contents, file paths, audit details, secrets. Gender and age
exist only as group-by columns of historical_loans, never as filters, and only groups of at
least 100 rows are returned. The answer shows how the question was read ("default rate in
historical_loans by loan_intent"), the table and the chosen chart. On 20 test questions with
known answers (`eval/query_questions.json`): see "query_data accuracy" under Evaluation.

**Tool design rules**

- **Bounded and logged (rule 12).** Every LLM and Kev call has a timeout and one retry on a
  connection error; invalid output gets at most one retry quoting the error; the assistant may
  make at most 6 tool calls per question, the A-tools Coordinator 8. Every call and tool call
  writes an `audit_log` row (model, purpose, duration, input and output tokens, images, attempt),
  never the API key or document images.
- **Read-only.** Tools never write decisions or change an application's status.
- **Numbers are checked.** Code compares every number in a recommendation's explanation, a Mode
  A finding or an assistant answer with its sources (the snapshot, Kev's scores, tool results),
  allowing normal rounding. A failed recommendation check marks the case `VALIDATION_FAILED`; an
  assistant answer with unverified numbers is shown with a warning.
- **Reason codes are an enum** in Mode A's schema (this application's flag codes,
  `MODEL_DRIVER:<term>` codes and the general reasons), checked again in step 8; Kev's reason
  codes come from the same list by construction (Q2 asks only about applicable codes).

**Tracing (optional, local).** With `MLFLOW_ENABLED=true`, `tracing.py` records MLflow traces in a
local store (`MLFLOW_TRACKING_URI`, default `sqlite:///mlflow/mlflow.db`, git-ignored), experiment
`loan_system`, and the supervisor starts the MLflow UI (http://localhost:5000, `MLFLOW_PORT`): a
trace per workflow run (its root span carries the `run_id` and the application id), a CHAIN span
per step, an LLM span per school-server call (model, purpose, text messages, token counts,
attempt, error), per Kev request and per d1 request, AGENT spans for the assistant and the
A-tools Coordinator, and TOOL spans for every chat tool call and every outbox send. Each audit row
written inside a span stores its `trace_id`, so a trace and the official audit log can be matched.
The evaluation scripts log their results as MLflow runs (parameters, numeric results as metrics,
the result file as an artifact). Off by default (a no-op); spans never carry the API key, headers
or images; any tracing error is swallowed and an unreachable MLflow fails fast, so tracing can't
break the app. `audit_log` stays the official record. Tested off (no trace id written), on (the
run's trace read back with all its step, Kev and d1 spans, its id equal to the audit rows'; no
key, header or image in any span), with MLflow unreachable (the run and a chat question
completed), and in the UI (the experiment's traces listed).

## Architecture

```mermaid
flowchart LR
  subgraph TEAM["System boundary: the team's computer"]
    SUP{{"Supervisor: python run.py<br/>starts, watches and stops every process<br/>applies worker controls"}}
    subgraph UI["Dashboard process (Streamlit)"]
      P3["3 Score an applicant · bulk intake<br/>records events"]
      P4["4 Officer review queue<br/>HUMAN CHECKPOINT: decisions, approvals"]:::human
      P6["6 Operations<br/>monitor, workers, interventions, timeline"]
      PO["1 Portfolio · 2 Model · 5 Audit log"]
      CHAT["Chat panel on every page<br/>assistant.py · query.py · reports.py"]
    end
    INBOX[/"inbox/ JSON + documents<br/>simulated webhook (event source)"/]:::simulated
    CLI["workers.py<br/>second terminal"]
    subgraph WK["Workers: worker-main (permanent) and worker-1..N (one per application)"]
      EVQ["events.py · claim (worker id), dedupe, timers"]
      WF["workflow.py · steps 1 to 9<br/>extraction.py · doc_check.py · consistency.py · snapshot.py"]
      DEC["decision.py<br/>Kev 4B (official)"]
      OBX["outbox.py · approval re-check,<br/>idempotency key, lookup before retry"]
      SM["state_machine.py"]
    end
    KEV[("Kev 4B · llama.cpp<br/>localhost:8000")]:::local
    D1[("d1 2B · llama.cpp<br/>localhost:8080 · document check")]:::local
    PHX[("MLflow (optional)<br/>localhost:5000 · traces, eval runs")]:::local
    subgraph STATE["State and logs (SQLite, WAL)"]
      DB[("loans.db: applications, documents, fields, flags,<br/>risk_scores, snapshots, recommendations, kev_judgments,<br/>officer_reviews, approvals, outbox, events, controls,<br/>staged_applications")]
      AUD[("audit_log · append-only<br/>run_id, tokens, trace_id")]
      UP[("uploads/ · staging/ · reports/")]
      MOD[("models/ · EBM .pkl + .json")]
    end
    subgraph RCV["Simulated external systems (separate store)"]
      NS["notice service"]:::simulated
      CB["core banking"]:::simulated
      RDB[("receiver.db")]:::simulated
    end
  end
  LLM[("School LLM server · Ollama API<br/>outside the team's control")]:::external
  BUREAU["Credit bureau, real notice and core banking APIs,<br/>sign-in, a database server for several workers"]:::planned
  SUP -.->|"starts"| UI & WK & KEV & D1 & PHX
  SUP -->|"applies workers_* events,<br/>starts application workers"| DB
  P3 -->|"application_submitted"| DB
  INBOX --> EVQ
  P4 -->|"review_decision, notice_approval"| DB
  P6 -->|"cancel, pause, retry, worker controls"| DB
  CLI -->|"worker controls"| DB
  DB --> EVQ --> WF --> DEC
  WF --> SM
  WF -->|"page images, choice questions"| D1
  DEC -->|"typed questions"| KEV
  WF -->|"vision fallback only"| LLM
  CHAT --> LLM
  CHAT -->|"read-only SQL"| DB
  EVQ --> OBX -->|"send_notice, book_loan, lookup"| NS & CB
  NS & CB --> RDB
  WF --> DB & AUD & UP
  WF --> MOD
  WF -.-> PHX
  BUREAU -.-> WF
  subgraph LEGEND["Legend"]
    LA["implemented"]
    LH["human checkpoint"]:::human
    LS["simulated"]:::simulated
    LL[("local model service")]:::local
    LE[("external service")]:::external
    LP["planned, not built"]:::planned
  end
  classDef human fill:#efe9f8,stroke:#6a4fa0,color:#4d327a
  classDef simulated fill:#fff7e0,stroke:#b07415,stroke-dasharray: 6 3,color:#5c3800
  classDef planned fill:#f2f2f2,stroke:#898781,stroke-dasharray: 2 3,color:#52514e
  classDef external fill:#e3f3ef,stroke:#2b7a68,color:#1d5c4f
  classDef local fill:#f3e8fb,stroke:#7b3fa6,color:#4f2470
```

The supervisor (`run.py`) starts and watches every process; the dashboard and the workers are separate processes that share only the database: the
dashboard records events and never performs an external action (rule 16); the worker applies
events and carries out approved actions. State lives in `loans.db` (every result, event,
approval and outbox action), applicant files in `uploads/`, and the record of what happened in
`audit_log` (append-only). The receiver keeps its own `receiver.db`, which nothing else reads.
Kev, d1 and MLflow run locally; the only service outside the team's computer is the school LLM
server. Dashed orange: simulated (the receiver, the inbox webhook, plus the synthetic dataset and
generated documents); dotted grey: planned, not built.

**One worker, by design.** One worker process applies every event and sends every action, on
SQLite with one writer. Event claiming is already safe for several workers (a single
`UPDATE … WHERE status = 'pending'` claims an event, and a stuck claim is reclaimed after a
timeout); when several workers run at once, the database moves to a database server.

**When Kev is unavailable,** a case is still saved with its calculations, rule checks and risk
score, recommended `refer` and marked `KEV_UNAVAILABLE`; there is no Qwen backup, the queue orders
by rules, and the officer decides. Tested in the Milestone 3 cases ("Kev stopped": the officer's
approval still executed once).

```
loan_system/                 the repository
├── run.py               The supervisor: starts and watches every process, one terminal
├── worker.py            A worker: inbox, timers, events, outbox (python worker.py [--once], or run.py's roles)
├── workers.py           Worker controls from a second terminal (status, limit, pause, resume)
├── load_data.py         Loads the dataset into loans.db (provided)
├── loan_system/         The system's modules (a package; imported as loan_system.<module>)
│   ├── db.py                SQLAlchemy models, get_engine() (SQLite settings, migrations, triggers), log()
│   ├── settings.py          The configurable settings and their duration overrides
│   ├── state_machine.py     Application states, allowed transitions, transition()
│   ├── events.py            Events: record (dedupe by event_id), claim by type and worker, reclaim, release
│   ├── resources.py         Measured resources, the worker limit and the suggested number
│   ├── bulk.py              Bulk intake: staged application sets, Start, Run again
│   ├── workflow.py          Steps 1 to 9 in order, resume, re-run
│   ├── extraction.py        Step 2: text layer, OCR, label parser, vision fallback
│   ├── document_reader.py   Qwen vision reader and step 3 validation
│   ├── doc_check.py         The document check: d1 2B per page, confirmed by code
│   ├── consistency.py       Consistency checks across documents
│   ├── calculations.py      Financial Calculator and rule checks (RULES)
│   ├── features.py          The risk model's features and the protected attributes it never uses
│   ├── risk_scorer.py       RiskScorer and latest_model_path()
│   ├── snapshot.py          Input snapshot, hash, case_summary
│   ├── decision.py          Decision modes: Kev (official), Qwen Mode A (evaluation only)
│   ├── kev.py               Kev 4B client, kev_judgments, the kev_scores_wide view
│   ├── coordinator.py       A-tools: the tool-calling Coordinator over the snapshot (evaluation only)
│   ├── validation.py        Number check, step 8 output validation, step 9 gatekeeper
│   ├── oversight.py         Roles, proposals, notices, approvals, decisions
│   ├── outbox.py            Executing approved actions safely
│   ├── queue_priority.py    The one review queue: rule tiers, Kev scores, aging
│   ├── monitor.py           The Operations monitor and the waiting-time fairness aggregate
│   ├── operating_cost.py    Live review time and chat cost for the Operations page (from audit_log)
│   ├── timeline.py, timeline_chart.py   The run timeline
│   ├── llm.py               The one client for the school LLM server (Ollama API), tool-capable models
│   ├── tracing.py           Optional MLflow tracing (no-op unless MLFLOW_ENABLED=true)
│   ├── assistant.py, query.py, reports.py   The chat assistant, query_data, the review tool
│   ├── documents.py         Document storage (uploads/<application_id>/), SHA-256, page rendering
│   └── receiver/            Simulated external systems (notice service, core banking), own receiver.db
├── scripts/             train_ebm.py (train the EBM), make_samples.py (the sample documents)
├── app/                 Home.py, shared.py, bulk_tab.py, pages/1_ to 6_ (the dashboard)
├── eval/                run_cases.py, run_m3_cases.py, speed_test.py, compare_m3.py, run_query_eval.py,
│                        cost_model.py, latency.py, query_questions.json, prices/, results/
├── samples/             Fictional sample documents marked SAMPLE (committed)
├── test_profiles/       doc_check/: five test applications for the document check (committed)
├── docs/                production.md, benchmarks.md, timeline images, screenshots
├── models/, models_experiments/, uploads/, inbox/, staging/, reports/, mlflow/, .run/   (git-ignored)
└── requirements.txt, .env.example
```

**Simulated receiver.** `receiver/` stands for two outside systems, a notice service and a core
banking system, with its own SQLite file (`receiver.db`, git-ignored, `RECEIVER_DATABASE_URL`).
Nothing else reads that file: the project calls `send_notice(key, payload)`,
`book_loan(key, payload)` and `lookup(key)`, as it would call real services. Every request
carries an idempotency key; a key already processed returns the original result with no second
effect. Failures can be injected (`set_faults`): fail the next N requests, add a delay, or
process a request but lose its confirmation. The Operations page shows what the receiver has
done. The notice service is simulated: every notice it receives is marked SAMPLE, and the wording
of a real adverse action or approval notice is outside this project (the template only shows the
content an officer approves, bound to its hash).

**Tables** (`loans.db`)

| Table | Holds |
|---|---|
| `historical_loans` | The 45,000-row training dataset, loaded by `load_data.py` |
| `applicants` | One row per person (latest profile); age and gender are stored for fairness checks only |
| `applications` | One row per loan request, with status (state machine), current step and run id |
| `documents` | File path, original name, type, size, SHA-256 and page count (not the file) |
| `extracted_fields` | Each extracted value with its page, `method` (text, ocr, vision, officer, code), `needs_review` and `verified_by_human` |
| `calculations` | Each metric with its inputs, formula and assumptions |
| `flags` | Rule and consistency flags with severity and evidence (value and limit) |
| `risk_scores` | Model version, default probability and every term's contribution |
| `snapshots` | The input snapshot of each run and its hash |
| `recommendations` | approve/deny/refer, reason codes, explanation, confidence, validation, marking and reasons, `mode`, `official`, `snapshot_hash` |
| `kev_judgments` | One row per Kev keyword: question, options, scores, snapshot hash, purpose (decision or priority), duration |
| `officer_reviews` | The officer's decision and role: the only place a final decision is recorded |
| `approvals` | Each approval of an external action: action, target, content hash, who, role, expiry, used or expired |
| `outbox` | External actions: idempotency key, payload, approval, status, attempts, lookups |
| `events` | Every event: source event id (unique), type, payload, status, attempts, duplicates |
| `controls` | Worker controls set through events (sending paused) |
| `audit_log` | Every action by code, model, Kev, tools and officers, with run id and trace id; append-only (ORM guard and SQLite triggers) |

The view `kev_scores_wide` has one row per application and one column per Kev keyword.

## Data

Kaggle dataset `udaymalviya/bank-loan-data`: 45,000 rows, 14 columns, synthetic. `loan_status = 1`
means default (confirmed by the target check: status 1 has higher interest rates, higher
loan-to-income and lower credit scores).

**Cleaning decision.** All 22,858 applicants with `previous_loan_defaults_on_file = "Yes"` have
`loan_status = 0`, an artifact of how the data was generated. Kept as is, the model would learn
that a previous default lowers risk. Training and analysis use only the 22,142 rows with "No"
(default rate 45.2%), the column is not a model feature, and prior defaulters are sent to the
officer by the critical `PREVIOUS_DEFAULT_ON_FILE` rule. `historical_loans` keeps all rows.

| Variable | Default rate below the limit | Default rate past the limit | Limit |
|---|---|---|---|
| Credit score | 56.9% (550 to 599) | 74.0% (500 to 549) | below 550 |
| Loan-to-income | 50.1% (0.20 to 0.25) | 87.1% (0.25 to 0.30) | 0.25 or above |
| Payment-to-income (36-month term) | 53.1% (0.075 to 0.10) | 86.8% (0.10 to 0.125) | 0.10 or above |

A band is high risk when its default rate is at least 1.5 times the cleaned average (67.7%);
the limit is where the high-risk bands start.

## The model

An **Explainable Boosting Machine** is a generalized additive model: the log-odds of default is a
baseline plus one learned shape function per feature. Each shape function is a lookup table, so
the score for any applicant is exactly the baseline plus one contribution per feature. That is
what the waterfall shows, and the Model page draws every shape function. The main model has no
interaction terms, so every contribution belongs to a single feature.

**Features (8):** education, income, home ownership, loan amount, loan intent, interest rate,
loan-to-income, credit score. **Never used:** gender and age (protected; fairness report only),
the previous-default column (data artifact), and employment experience and credit history
length (removed because they track age closely, see below).

**Variant chosen: c.** Four variants were trained on the same split (17,713 training and 4,429
test loans, `random_state=42`):

| Variant | AUC | Brier | Terms | Lowest fairness ratio (n ≥ 100) |
|---|---|---|---|---|
| a: EBM defaults (10 features, 30 interactions) | 0.9413 | 0.0937 | 40 | 0.939 |
| b: no interactions | 0.9202 | 0.1109 | 10 | 0.918 |
| **c: b without employment experience and credit history length (chosen)** | **0.9204** | **0.1108** | **8** | **0.928** |
| d: c without interest rate | 0.8769 | 0.1411 | 7 | 0.946 |

The written rule from phase 2 (simplest variant within 0.01 AUC of the best, no fairness ratio
below 0.8) picked variant a. The project team then chose **variant c**: it gives up 0.021 AUC
against variant a in exchange for a model with one readable term per feature and without the two
features that act as stand-ins for age. Compared with variant b, dropping the age proxies cost
nothing (AUC 0.9204 vs 0.9202).

**Test-set metrics** (4,429 loans): AUC 0.9204, accuracy at 0.5 84.3%, Brier score 0.1108.
At the 0.5 threshold it catches 79.0% of defaults (1,579 of 2,000) and flags 11.4% of repaid
loans (276 of 2,429); 85.1% of the loans it flags actually defaulted.

**Calibration.** In every band of predicted probability, the actual default rate is within
0.051 of the average prediction (largest gap at 0.5-0.6: 0.548 predicted, 0.498 actual, 201
loans).

**Fairness** (share not flagged high risk, divided by the largest group's): female 1.000,
male 1.000; under 25 0.928, 25-34 1.000, 35-49 1.021, 50+ 1.022 (small sample, 56 people).
No group falls below the four-fifths line.

**Age proxies.** Employment experience correlates +0.96 with age and credit history length
+0.86 (cleaned rows). They are not model inputs; the training script still reports the
correlations so the effect stays visible.

## Evaluation

`eval/run_cases.py` runs the workflow on test inputs, always on a copy of the database, and
writes Markdown and JSON results to `eval/results/<date>/` (see [`eval/README.md`](eval/README.md)).
Interpretations are drafts for the team to review.

### Test cases (Milestone 2)

These Milestone 2 results were produced with the Milestone 2 workflow (vision Document Reader,
pattern review, tool-calling Coordinator) and are kept as they were measured; the Milestone 3
results follow. The three cases the Milestone 2 requirement asks for come first.

| Case | Requirement | Expected | Actual (2026-10-12, `qwen3.5:35b`) | Result |
|---|---|---|---|---|
| Clean sample (S06), then a scripted officer approval | **1. Representative successful case** | Completes steps 1 to 9; approve or refer; validation passes; pauses at `in_review`; the officer's approval is written to `officer_reviews` and the status becomes `approved` | No flags, probability 0.0238; **approve**, confidence 0.9, validation passed; paused at `in_review`; "Eval Officer" approved, status `approved`; extraction 10/10; 26.6 s | pass |
| Planted mismatch (S01) | **2. Different input condition / branch** | `INCOME_MISMATCH` critical flag; marked for additional review | `INCOME_MISMATCH` (critical) and a pattern finding `INCOME_DISCREPANCY_FORM_PAY_STUB` (warning); **refer**, confidence 0.85, validation passed; marked `CRITICAL_FLAG:INCOME_MISMATCH`; extraction 10/10; 27.6 s | pass |
| Text file renamed to `.pdf` | **3. Invalid or failing case** | Rejected by the file-signature check; stops at step 1 as `stopped_incomplete` | `stopped_incomplete`: "document: bank_statement (Only PDF, PNG and JPG files are accepted.)" | pass |
| Missing bank statement | Extra: failing case | Stops at step 1 as `stopped_incomplete` | `stopped_incomplete`, missing "document: bank_statement" | pass |
| LLM turned off | Extra: fallback path | Saved with calculations, rules and score; `refer`; `LLM_UNAVAILABLE` | `in_review`, `refer`, probability 0.6342, marked `LLM_UNAVAILABLE, EXTRACTION_NEEDS_REVIEW` | pass |
| Interrupted then resumed | Extra: recovery path | Completes with no step run twice | Stopped at `risk_scoring`, resumed to `in_review` (Coordinator `refer`, validation passed), no step run twice | pass |

Run with `qwen3.5:35b` (`LLM_MODEL_ACTIVE`). Per step in cases 1 and 2: Document Reader about
7 s for both documents, pattern review 5 to 7 s, Coordinator and validation about 14 s. Without the
LLM, a run takes about 0.02 seconds. The LLM cases need the school server (campus network or VPN).
An earlier run of the same six cases with `qwen3.5:latest` also passed all six, at 94 s and 155 s
for cases 1 and 2 (`eval/results/2026-10-11/`).

**Measured outcomes** (no Milestone 1 target was set): 26.6 and 27.6 seconds per application
with the LLM; extraction accuracy 10/10 on both sampled applications; planted mismatches caught
1 of 1. On all 20 samples (below): 200/200 fields and 5 of 5 planted mismatches caught.

### Milestone 3 test cases

`eval/run_m3_cases.py` runs nine cases, each on its own copy of `loans.db` and a fresh
`receiver.db`, with real worker processes (killed and restarted where the case says so) and, for
the restart case, a real Streamlit server opened in a headless browser. Official decision mode:
Kev, 9 of 9 passing. Results: [`eval/results/2026-11-04/m3_cases.md`](eval/results/2026-11-04/m3_cases.md);
reruns with the current code also passed 9 of 9.

| Case | Demonstrates | Verified by | Actual | Result |
|---|---|---|---|---|
| Approved run | Review completes; the approved actions occur | Receiver: exactly 1 loan, 1 approval notice | Kev `approve`; case `completed`; 1 loan, 1 approval notice | pass |
| Rejection | Action withheld; correct state | 0 loans; 1 adverse notice after its approval; `completed` | After the denial `denied` and no effect; after the notice approval 1 adverse notice, 0 loans, `completed` | pass |
| Timeout | Unreviewed case escalates; expired approval isn't executed | `escalated`, then `expired`; 0 effects | Deadline (5 s in the test) → `escalated`; approval while sending was paused expired (4 s) → `expired`; after sending resumed still 0 effects | pass |
| Duplicate event | Same inbox event and same approval event twice | One application, one approval, exactly 1 loan | 1 application; the second approval event counted as a duplicate; 1 loan | pass |
| Lost confirmation | Booking processed, confirmation lost; worker killed and restarted | Lookup by key; still exactly 1 loan; outbox `confirmed` | Killed while the booking was `unconfirmed`; after the restart 1 lookup, `confirmed` after 1 attempt; 1 loan | pass |
| Interrupted and resumed | Worker killed mid-workflow | Resumes from saved state; no step twice | Killed during the decision step; the restarted worker reclaimed the event; `in_review`; no step completed twice | pass |
| Pending review survives a restart | Worker and dashboard stopped and restarted | Same proposed action and snapshot hash; approval after the restart executes; 1 loan | Still `in_review`, content and snapshot hashes unchanged; 2 worker and 2 dashboard starts recorded; the approval executed; 1 loan | pass |
| Second approval | Loan above the limit | Waits for the senior officer; booked only after both approvals | $30,000: Kev `deny`, so the loan officer's approval also disagreed and the case went to `escalated` (senior queue) with 0 loans; `completed` with 1 loan after the senior officer | pass |
| Kev stopped | Kev doesn't answer during the run | `refer`, `KEV_UNAVAILABLE`, no Qwen backup; the approval still executes | `refer`, `KEV_UNAVAILABLE`, 0 Qwen decision calls; after the officer's approval `completed`, 1 loan | pass |

Durations are shortened for the timeout case (`REVIEW_DEADLINE_SECONDS`,
`APPROVAL_EXPIRY_SECONDS`); every duration setting has seconds and minutes overrides for tests.
The amount rule on its own (`awaiting_second_approval` when the recommendation agrees) was
tested separately in Part D.

### Speed test: Kev vs Qwen

`eval/speed_test.py` timed only the decision step on the same 20 snapshots (S01 to S20), after
one untimed warm-up call per model ([`speed_test.md`](eval/results/2026-11-04/speed_test.md)):

| Mode | Model | Median s per application | Slowest s | Calls |
|---|---|---|---|---|
| B: Kev, Q1 to Q3 in one request | `ggml-org/Kev-4B-GGUF:Q8_0` (local) | 2.89 | 3.32 | 20 |
| A: Qwen, one call on the case summary | `qwen3.5:35b` (school server) | 43.43 | 76.46 | 20 |

**Kev is faster, by 15 times on the median.** Queue priority scoring (Kev, two questions) took a
median of 2.46 s per case. The two modes' recommendations agreed on 14 of 20 snapshots. By the
team's decision rule, Kev is therefore the only official decision mode.

### Phase 3 comparisons (Part K)

`eval/compare_m3.py`, same inputs for each method, on a database copy
([`compare_m3.md`](eval/results/2026-11-04/compare_m3.md)).

**Extraction** (all 50 documents of S01 to S25, including the new layouts and the two photos):

| Method | Documents | Fields correct | Median s per document | Slowest s |
|---|---|---|---|---|
| Text layer (PDFs) | 48 | 240/240 | 0.013 | 0.085 |
| OCR (RapidOCR, every document) | 50 | 250/250 | 2.0 | 4.6 |
| Qwen vision (every field) | 50 | 250/250 | 3.4 | 4.2 |

Documents needing the officer: 0 of 50 with the chain alone (`no_llm`) and 0 of 50 with the
fallback (`hybrid`). The text layer is about 250 times faster than vision at the same accuracy
on these documents. The first run found a real bug: vision failed on both photos (HTTP 413 from
the school server's proxy for an 896 KB PNG); large pages are now sent as JPEG under 400 KB, and
the table is from the run after the fix.

**Decision modes** (the same 20 snapshots, S01 to S20):

| Mode | Validation passed | Planted mismatches not approved | Median s | Calls | Input / output tokens | approve / deny / refer |
|---|---|---|---|---|---|---|
| B: Kev 4B (official) | 20/20 | 5/5 | 2.88 | 20 | 86,919 / 0 | 7 / 12 / 1 |
| A: Qwen, case summary | 20/20 | 5/5 | 39.16 | 20 | 118,255 / 3,826 | 4 / 9 / 7 |
| A-tools: Coordinator over the snapshot | 16/20 | 5/5 | 11.18 | 60 | 131,008 / 12,271 | 3 / 6 / 11 |

Agreement: B vs A 14/20, B vs A-tools 10/20, A vs A-tools 14/20. Kev is the most decisive (one
`refer` in 20), the Coordinator the most cautious (11).

**Why 4 A-tools answers failed validation.** A-tools was run again on the 4 snapshots, on a
database copy built as for K2 (hashes identical), kept until the reasons were read. S02, S12 and
S20 failed again, each with `NUMBER: explanation states numbers no tool returned: 0.5`. S06
passed this time, because its new explanation didn't cite the threshold; K2's S06 explanation,
validated again against the same snapshot, fails on the same `0.5`. Each says the default
probability is above or below "the approval threshold of 0.5". The threshold is real
(`validation.HIGH_RISK`), and A-tools knows it from its system prompt, but its tools read only
the snapshot, which holds no policy threshold, so the number check rightly rejects it as
untraceable. Four other A-tools explanations cite 0.5 and passed only because an unrelated
snapshot value rounds to 0.5 at one decimal (S03 and S05: a 0.5429 contribution; S07: 0.4757;
S19: 0.498): the check matches numbers by value, not by meaning. No reason-code or consistency
failure occurred. The rerun's calls took 200 to 370 s each; the school server was slow that day
(K2's median was 11 s). Every mode kept all 5 planted mismatches
from being recommended for approval. The explanations were exported without labels
(`explanations_blind.csv`, 60 explanations; the key in `explanations_key.json`) and rated blind
(next section). Interpretation for the team (draft): Kev's speed comes with more firm `deny`
recommendations on cases the other modes refer (S01, S02, S08, S11), which the officer and, on
disagreement, the senior officer still decide.

### Explanation ratings

Rated blind by a panel of three outside AIs from the case summaries, told to ignore format and
writing style ([`explanation_ratings.md`](eval/results/2026-11-04/explanation_ratings.md); the
rater files in `eval/results/2026-11-04/ratings/`). Each rater scored all 60 K2 explanations
(20 per mode, shuffled, no mode labels) for clarity, accuracy and usefulness from 1 to 5, checking
accuracy and usefulness against the case summary of the same snapshot (the summaries are
`snapshot.case_summary` of S01 to S20, with hashes identical to K2's). They were told not to count
the system's own confidence scores as errors. Before combining, the three files were checked
against `explanations_blind.csv`: the same 60 ids, samples and texts, and no blank score.
`explanations_blind.csv` itself stays unscored.

| Mode | Rows | Clarity | Accuracy | Accuracy, corrected | Usefulness | Validation passed (code, K2) |
|---|---|---|---|---|---|---|
| B: Kev 4B (official) | 20 | 4.98 | 5.00 | 5.00 | 4.00 | 20/20 |
| A: Qwen, case summary | 20 | 4.12 | 5.00 | 5.00 | 3.95 | 20/20 |
| A-tools: Coordinator (evaluation only) | 20 | 3.93 | 4.68 | 4.95 | 4.72 | 16/20 |

Means of the three raters (60 scores per cell). Per rater (1 / 2 / 3): Kev usefulness 4.40 /
3.75 / 3.85; Mode A clarity 3.75 / 3.85 / 4.75; A-tools accuracy 4.20 / 4.90 / 4.95. The
validation pass rate is the code-measured check of every number and reason code against the
snapshot; the panel's accuracy is a separate reading of the same text against the case summary.

- **Kev's accuracy is a property of the design.** Kev's explanation is a template filled by code
  from the snapshot and Kev's scores (`decision.explain_kev`), so its numbers can't be wrong; the
  5.00 is reported as a result of that design, not as a judgment of the model. Kev's fixed format
  can be recognized, so its rows were not fully blind; accuracy and usefulness were checked
  against the case summary, not judged on style.
- **Kev by recommendation.** Kev's usefulness was 4.53 on its 12 denies, 3.29 on its 7 approves
  and 2.67 on its 1 refer (per rater, approve: 4.00 / 2.86 / 3.00). The template prints the
  model's drivers only in the sentence "Principal reasons if the decision is adverse", and only for
  reasons Kev scores 0.5 or more, so 9 of Kev's 20 explanations (all 7 approves, the refer and one
  deny, S02) name no risk driver or protective factor. The raters' notes say so on 12 Kev rows
  ("misses the main risk drivers and protective factors"). This is the reason for the first item
  in Next steps.
- **The 0.5 threshold.** 8 A-tools explanations say the default probability is above or below
  "the 0.5 threshold for approval". Rater 1 scored their accuracy 3 ("not in case"); raters 2 and 3
  scored 5. Raters 2 and 3 were right that the statement is true: the threshold is in the
  decision code (`validation.py`, `HIGH_RISK = 0.5`, no approve at or above it, enforced on every
  mode), A-tools knows it from its system prompt, and every one of the 8 states the comparison in
  the right direction. It is not in the case summary, nor returned by any A-tools tool, which is
  why rater 1 couldn't confirm it. With those 8 scores set to 5, A-tools' accuracy is 4.95
  instead of 4.68 ("corrected" column); the rater files are unchanged.
- **Agreement.** Exact agreement per score and pair of raters ranges from 22 to 59 of 60 rows, and
  within 1 point from 51 to 60. Raters 2 and 3 agree on accuracy on 59 rows, but almost every
  accuracy score is 5; no pair agrees on all three scores on more than 18 of 60 rows, so there is
  no sign that two raters are the same model.
- **Prose and the recommendation.** The notes say 14 of the 40 prose explanations (Mode A 5,
  A-tools 9) don't state the recommendation in the text, which lowered their clarity (3.52 against
  4.29 for the other prose rows). Page 4 shows the recommendation separately, above the
  explanation; the raters saw the text alone.
- **What each mode gets wrong** (the 3 lowest rows per mode are in the report): Kev omits drivers
  (S02 deny, S07 refer, S05 approve); Mode A omits drivers and, on S04, the
  `PAY_FREQUENCY_INCONSISTENT` warning and the recommendation; A-tools implies the recommendation
  instead of stating it.
- **A-tools validation failures:** the 4 A-tools answers that failed K2's validation (S02, S06,
  S12, S20) are four of these eight: their "0.5" matches no number in the snapshot (details under
  "Phase 3 comparisons"). Here the code's check and the panel disagree: the statement is true,
  but it isn't traceable to the snapshot, which is what the check requires.

### query_data accuracy

20 questions with known answers ([`eval/query_questions.json`](eval/query_questions.json)), on a
database copy with 4 sample applications, `qwen3.5:35b`. A question is correct when the rows its
`query_data` call returned equal the rows of the question's reference SQL (written for the test,
never shown to the model). **First run: 18 of 20**: the model filtered `previous_default_on_file`
with `true` and `loan_intent` with `venture` instead of the stored "Yes" and "VENTURE". After the
tool description listed the exact category values (and an empty result returns them as a hint):
**19 of 20** ([`query_eval.md`](eval/results/2026-11-04/query_eval.md)); the remaining miss
(Q18): after a tool error the model said it couldn't answer, rather than giving a wrong number.

### Document Reader accuracy

On the 20 generated samples (40 documents, `qwen3.5:35b`): **100% field accuracy (200/200),
100% page accuracy, 100% valid JSON**, annual income correct for 20 of 20. Cropping page images
to their printed content was essential: on full pages, bank statement balances came back null and
accuracy was 72.5% (145/200).

### Model comparison

`python eval/run_cases.py --compare qwen3.5:latest,qwen3.5:35b --samples all` ran the full
workflow on all 20 samples with each model (results in `eval/results/2026-10-12/compare.md`):

| Measure | `qwen3.5:latest` | `qwen3.5:35b` |
|---|---|---|
| Extraction field accuracy | 200/200 (100%) | 200/200 (100%) |
| Valid JSON (Document Reader) | 40/40 | 40/40 |
| Planted mismatches caught (`INCOME_MISMATCH`) | 5/5 | 5/5 |
| False mismatch flags | 0/15 | 0/15 |
| Pattern-review findings on planted samples | 4/5 | 5/5 |
| Pattern-review findings on clean samples (false) | 0/15 | 1/15 |
| Validation pass rate | 17/19 (89.5%) | 20/20 (100%) |
| Invalid-output retries used | 0 | 0 |
| Average seconds per application | 113.3 | 38.3 |

**Decision (the E10 rule of the Milestone 2 specification): `qwen3.5:35b`**, set as `LLM_MODEL_ACTIVE`. The smaller
model would be used if it were within 5 points on extraction (it is: 100% vs 100%), caught at
least as many planted mismatches (it did: 5 vs 5), and had a validation pass rate within 5 points.
It doesn't: 89.5% vs 100%, 10.5 points lower. **This reverses the earlier one-sample choice**
(`qwen3.5:latest`, from sample S09), which could not separate the models.

What the failures were: for `qwen3.5:latest`, two explanations stated numbers no tool returned
(`$111,914` for a documented 111,914.92, which is truncation rather than rounding, and `$117`),
and on S01 pattern review timed out twice (120 s each), so that case was marked `LLM_ERROR` and
had no recommendation to validate (hence 19, not 20). For `qwen3.5:35b`, the one false pattern
finding (S03, `DEPOSITS_EXCEED_EXPECTED_PAY_PERIOD_INCOME`) is a warning that the officer sees with
its cited fields; it did not change any rule flag. `qwen3.5:35b` was also about three times faster
on this server. The pattern-review prompt fix from E5 (withdrawals are not extracted) held for the
problem it targeted: no finding that the closing balance differs from the opening balance plus
deposits, and no finding at all on S16, the sample that triggered it. The S03 finding above is a
different deposits claim (deposits higher than one pay period would explain).

### Test data

`scripts/make_samples.py` builds the test documents from `historical_loans`. Everything below is read
from that script.

- **What a sample is.** One fictional applicant with a one-page pay stub and a two-page bank
  statement, as PDFs: 20 samples, 40 documents, in `samples/` (committed; every page is marked
  SAMPLE). `samples/answer_key.json` holds,
  per sample, the historical row id, the fictional name, whether a mismatch is planted and its
  factor, the 11 form values taken from the historical row, and for each document the correct
  value and page number of every field the Document Reader extracts (plus net pay and the
  annual income code should compute).
- **How the applicants are chosen.** A random sample of 20 cleaned rows (no previous default),
  `random_state=42`; a second random generator with the same seed makes every other choice. With
  the fixed seed and a fixed PDF creation date, every run writes byte-identical files.
- **Names.** "First Last (sample Sxx)" from two fixed lists of 10; employers come from a list of
  10 fictional companies, banks from a list of 4 fictional banks. Employee IDs and account
  numbers are random digits (the account number is masked).
- **Pay stub.** The pay period is chosen at random among weekly, biweekly, semimonthly and
  monthly. Gross pay = stated income × factor ÷ periods per year (52, 26, 24, 12), rounded to the
  cent. Deductions are fixed shares of gross pay (federal 12%, state 4.5%, Social Security 6.2%,
  Medicare 1.45%) and net pay is gross minus deductions, so the reader must pick gross, not net.
  The pay date is 2026-09-25 (weekly, biweekly) or 2026-09-30 (semimonthly, monthly), and the pay
  period runs before it (for example 1 to 15 September for semimonthly).
- **Bank statement.** Statement period 1 to 30 September 2026. Page 1: account holder, masked
  account number, period, opening balance (random, 400 to 9,000) and closing balance. Page 2: six
  transactions on 3, 7, 15, 21, 28 and 29 September: two payroll deposits that add up to stated
  income ÷ 12, and four withdrawals (rent or mortgage at 25 to 35% of monthly income, groceries
  250 to 700, utilities 90 to 260, a card payment 100 to 900), then total deposits and total
  withdrawals. Closing = opening + deposits − withdrawals.
- **Watermark.** Every page carries "SAMPLE - NOT A REAL DOCUMENT" three times: a red header, a
  grey diagonal across the page, and the footer with the page number.
- **Planted mismatches.** 5 of the 20 samples, picked at random with the same seed: S01, S04,
  S08, S09 and S17. Only the pay stub changes: its income is 1.2 to 1.4 times stated income
  (factor drawn at random, kept in the answer key). The form and the bank statement stay at
  stated income, so the pay stub disagrees with both, which is the situation `INCOME_MISMATCH`
  and pattern review are meant to catch.
- **New samples S21 to S25 (Phase 3)**, written after the originals with their own seed
  (`--new-seed 2026`, from rows the originals didn't use), so S01 to S20 and their random values
  never change; `python scripts/make_samples.py --only-new` writes only these. S21 to S23 use a
  **different layout** (other labels and order: "Payment date", "Pay schedule: Every two weeks",
  "Gross earnings" with this-period and year-to-date columns, a one-page statement with
  "Beginning balance", "Deposits and credits", month-name dates and deposits naming the payer;
  deposits are net pay and fit the pay frequency). S23's deposits name another employer (a
  planted `EMPLOYER_NAME_INCONSISTENT`). S24's pay stub and S25's bank statement are
  **photo-like images** (rotated 1.2° and −1.5°, noise, lower contrast, slight blur; JPEG and
  PNG). Their answers are in `samples/answer_key_new.json`; `answer_key.json` is untouched.
  `samples/originals.sha256` records the SHA-256 of every original file (S01 to S20 and
  `answer_key.json`); a full regeneration reproduces all 41 byte for byte.
- **The originals are kept byte for byte**, so results stay comparable with Milestone 2 and with
  every earlier result that refers to them. Their bank statements always show 2 payroll deposits,
  whatever the pay frequency, so the weekly and monthly samples (11 of the 20: S01, S06, S13, S17,
  S19 weekly; S02, S04, S08, S10, S16, S18 monthly) get `PAY_FREQUENCY_INCONSISTENT` (a warning).
  The check is correct: a weekly pay stub with 2 deposits in 30 days is inconsistent. S21 (new
  layout, deposits that fit the pay frequency) passes it, and S23's planted employer mismatch is
  caught (`EMPLOYER_NAME_INCONSISTENT`).
- **Scope of the samples.** Generated documents: the photo-like images are simulated, not real scans;
  there are only two layouts per document type; and every planted income gap is 20% or more,
  far above the 15% limit, so no sample tests a borderline case.

## Model benchmarks

[`docs/benchmarks.md`](docs/benchmarks.md) documents the chat models on the school server; it
changes no model choice. A graph plots a published score (the Artificial Analysis Intelligence
Index, from its 2026-04-13 article on open models under 32B) against the lowest OpenRouter provider
price for the same model (looked up 2026-11-30), each model with its own marker. Three of the 16
chat models have a score in that source (`qwen3.5:35b` 37, `gpt-oss:20b` and
`nemotron-3-nano` about 24); the others are listed under the graph with their price where
OpenRouter lists the same model. A latency table gives the cold and warm time to first token and
the load time of every model from the user's two test runs, and this project's before and after
measurements of `qwen3.5:35b` with `keep_alive` and the startup warm-up.

![Published score against cost](docs/benchmarks.png)

## Step contracts

| Step | Input | Operation or responsibility | Output | Validation and failure behavior |
|---|---|---|---|---|
| 1 Completeness check | Form fields (`full_name`, `person_income`, `person_education`, `person_home_ownership`, `loan_amnt`, `loan_intent`, `loan_int_rate`, `credit_score`, `previous_loan_defaults_on_file`; optional `loan_percent_income`, `term_months`); pay stub and bank statement files | Create or update the `applicants` row, create the `applications` row, store each file | `applicants`, `applications` (`status = submitted`), `documents` (path, name, MIME type, size, SHA-256, pages), files in `uploads/<id>/`, audit `intake` (with the form) and `completeness_check` | Missing or rejected document: `status = stopped_incomplete`, missing items in the audit row. Missing form field: refused, nothing saved |
| 2 Document Reader | `documents` rows and their files | Text layer or OCR → label parser; vision LLM fallback for failing fields (`EXTRACTION_MODE`) | Parsed values; audit `document_reader` rows ("read by text layer" or "read by OCR" with the fields found and failing, "vision fallback", "left for the officer") and one row per LLM call | Vision: fixable problem 1 retry; connection error 1 retry, then the fields stay `needs_review` |
| 3 Extraction validation | Parsed or vision values; page count | Check schema, types, pay period, dates, pages; compute annual income = gross pay × periods per year | `extracted_fields` (value, page, confidence, `method`, `extraction_model`, `needs_review`), an `annual_income` row computed by code, and the statement's `transactions` row; audit `extraction_validation` (with the method per field) | Any failed check or null required field: `needs_review = True`. On a re-run: annual income recomputed from the current fields as a new row |
| 4 Financial Calculator | Stored form values | `run_calculations`: loan-to-income, monthly payment, payment-to-income | `calculations` (metric, value, inputs, formula, assumptions); audit `calculations` | Income ≤ 0 or missing: ratios `None`; no term: 36 months assumed and recorded |
| 5a Rule and consistency checks | Form values, calculations, documented income (pay stub `annual_income`), extracted fields and statement transactions | `check_rules` against `RULES`; `consistency.check` | `flags` (`source = rule` or `consistency`, severity, evidence with value and limit); audit `rule_check` and `consistency_check` (what each check saw, or why it couldn't run) | None needed: deterministic code |
| 6 Risk Scorer | Form values (the 8 model features) | `RiskScorer.score` with the EBM in `models/` | `risk_scores` (model version, probability, contribution per term); audit `risk_scoring` | Missing feature: error; the scorer refuses a model whose features differ from `loan_system.features.FEATURES` |
| 6b Input snapshot | The current run's stored results | `snapshot.build`, `case_summary` | `snapshots` (data, hash); audit `snapshot` | Built once per run; Re-run checks builds a new one (new hash), so earlier approvals no longer match |
| 7 Decision | The snapshot (its case summary) only | Kev: Q1 to Q3 in one `/v1/systemone` request | `kev_judgments` (one row per keyword); audit `kev request`, `decision recorded` | Kev error: 1 retry on a connection error or timeout, then `KEV_UNAVAILABLE`, recommendation `refer`. Qwen: fixable reply 1 retry |
| 8 Output validation | Answer; the snapshot and the case summary (and Kev's scores) as number sources; flags; probability | `validate_recommendation` | Audit `output_validation` (failures, attempts, mode) | `VALIDATION_FAILED`, recommendation kept |
| 9 Review Gatekeeper | The decision records, flags, `needs_review` markers, confidence | `gatekeeper`, `_recommendation_row`; then `queue_priority.score_case` | `recommendations` (`mode`, `official`, `snapshot_hash`); `status = in_review`; audit `gatekeeper`; priority `kev_judgments` | Every case goes to the officer; without a usable answer the recommendation is `refer`. Kev down for priority: logged, the queue orders by rules |
| 10 Loan officer review | Everything above, the documents (hash-checked), the officer's name | Verify or correct fields; optionally Re-run checks; decide | `extracted_fields.verified_by_human`; `officer_reviews` (decision, reason codes, notes); `status = approved / denied / pending_applicant`; audit rows `human:<name>` | Name always required; deny needs a reason code; a decision is refused if the case is no longer in review |

## Production design and cost

Summary of [`docs/production.md`](docs/production.md) (deployment view, measured quantities,
prices with sources, latency and reliability, operational records):

- **Where it runs.** Today the dashboard, the worker, Kev, the databases and the files are all on
  the team's computer; the LLM is the school server, outside the team's control. In production
  the dashboard and the worker stay separate processes with one worker on SQLite. A database
  server is **planned** only if several workers run at once. The notice service and core
  banking are simulated by `receiver/`; no real systems or fees are in scope.
- **Measured per application** (10 samples end to end, 2026-11-30): 2 Kev requests (4,504 + 617
  input tokens, 8.7 s of a median 10.3 s of worker time), 0 vision calls, 38,912 bytes of database
  and 4,019 bytes of documents, 1 loan booked and 1 notice sent; a chat question takes 2.7 LLM
  calls (5,149 input, 418 output tokens).
- **Model cost.** The school server and Kev cost the team nothing per call today. At OpenRouter's
  published prices for the same models (looked up 2026-11-04), the model operations cost
  **$0.000215 per application, $0.81 a month at 3,750 applications** ($0.40 at half, $1.61 at
  double). Chat: no monthly estimate; questions × $0.000648 to $0.001987.
- **Officer cost.** 10 minutes per case (low 5, high 20), estimated from the review steps on
  page 4, at the BLS wage ($36.87 an hour): **$6.15 per case, $23,043.75 a month at 3,750**
  ($3.07 and $11,521.88 at 5 minutes; $12.29 and $46,087.50 at 20). At half and double the volume
  the monthly figures halve and double (table in `docs/production.md`).
- **Strongest saving:** the model operations are already minimal (Kev only; text and OCR read the
  documents, so no LLM call is in the processing path). Officer time is by far the largest cost
  (more than 28,000 times the model cost per case at the estimate), so the saving is in review
  time, which the page-4 evidence shortens; the officer still decides every case.
- **Targets:** processing under 2 minutes is **met** (median 7.3 s, slowest 12.7 s); the full case
  within 48 hours is **met in the test** (median 74 s with a scripted officer); with real officers
  it depends on their review time.

## What changed since Milestone 3

| Change | Reason |
|---|---|
| **One supervisor, `python run.py`**, starts and watches Kev, d1, the school-server check, the workers, Streamlit and MLflow in one terminal, with `[success]`/`[failure]` per step, a startup summary and one Ctrl+C to stop everything | Starting the system took several terminals and steps; a failure now says what it means, and nothing is left running after Ctrl+C |
| **`keep_alive` and a startup warm-up** for the school server | The first call to a cold model was several times slower than the next; the warm-up takes that delay at startup, in the background |
| **Shadow mode removed** | Kev is the only official mode; the shadow Qwen call cost 3 to 9 times the official model operations per shadowed case and a median 42 s of worker time, and Kev's safeguards (uncertain or unavailable marking, critical flags, validation, the officer's decision) stay |
| **A worker swarm**: one permanent worker and one application worker per application in progress, within a limit set from the computer's resources, with a suggested number from Kev's slots and share | Applications no longer wait for each other behind one worker; the limit keeps the computer responsive |
| **Bulk intake** on page 3 with a staged queue and Start | Many applications can be checked before anything is processed, run with a chosen number of workers, and run again to compare |
| **The chat panel** with tools run at the same time, a tools-used list, model chips and identifiers in Courier New | Answers needing several tools come faster; the officer sees what the assistant did and with which model |
| **The review tool** (`create_review`) | A progress review whose numbers all come from code, with the model writing only the text around them |
| **The d1 document check, confirmed by code** | A wrong document, someone else's document or an unreadable page is caught before the rules, without trusting a model alone |
| **MLflow replaces Phoenix** | One local tool for traces and for the evaluation scripts' results |
| **Model benchmarks** (`docs/benchmarks.md`) | A documented view of the school server's models: published score, price and measured latency |

## What changed since Milestone 2

| Change | Reason |
|---|---|
| The dashboard records **events**; a separate **worker** runs the workflow and every action | Long LLM steps no longer run in a browser session, a closed tab or crash loses nothing, and the dashboard can never perform an external action by accident (rule 16) |
| A **state machine** owns every status change | An event that doesn't fit the case's state (a late decision, a second approval) is rejected and logged instead of silently overwriting the status |
| **Approvals bound to a content hash and an expiry**, a second approval above $25,000, escalation rules, two roles | The officer approves exactly what will be sent; a re-run or an edit invalidates the approval; risky cases get a second person |
| **Outbox with idempotency keys**, lookup before retry, simulated notice service and core banking | Booking a loan and sending a notice happen exactly once even with duplicates, timeouts and lost confirmations |
| **Operations page**: monitor, interventions, run timeline | Work waiting for people is visible by urgency, and an operator can pause, cancel or retry without touching the database |
| **Text layer and OCR before vision** (RapidOCR, local) | Reading the printed text is exact, fast and free; vision now reads only what code can't (measured in Part K) |
| **Consistency checks in code** replace the LLM pattern review | Deposits, pay frequency and employer name are checkable by code with stated tolerances; the pattern review was the slowest step and once timed out |
| **Input snapshot and case summary**; the decision reads only those | Both decision modes start from the same hashed facts, and approvals bind to that hash |
| **Kev 4B as the only official decision mode**; Qwen Mode A and the tool-calling Coordinator kept for evaluation | Kev was 15 times faster on the decision step (median 2.9 s vs 43.4 s) and runs locally; the team's rule makes the faster mode official |
| **Kev orders the review queue within rule tiers**, with aging and a rule fallback | Urgent work comes first by rule; among equals, conflicting or delay-sensitive cases come first; no case waits forever |
| **`query_data`** replaces `portfolio_stats` | The assistant can answer many more data questions while the model still never writes SQL |
| **Run ids, token counts, optional tracing** (MLflow since Milestone 4) | Any run can be reconstructed and its cost measured; traces match audit rows by trace id |
| **New samples S21 to S25** (other layouts, photo-like images); the originals unchanged and committed | The extraction chain had to be tested beyond one clean layout without invalidating earlier results |

## Design decision records

| Decision | Rationale | Alternative | Trade-off | Evidence |
|---|---|---|---|---|
| **Model variant c** (8 features, no interactions) instead of variant a | One readable term per feature, and no features that act as stand-ins for age | Variant a: EBM defaults, 10 features, 30 interaction terms | AUC 0.9204 vs 0.9413 (−0.021), Brier 0.1108 vs 0.0937, accuracy 84.3% vs 86.7%; lowest fairness ratio 0.928 vs 0.939 | Same split (17,713 / 4,429 loans, `random_state=42`). Judged by: the phase 2 rule (simplest variant within 0.01 AUC of the best, no ratio below 0.8 for groups of 100+) picked a; the team overrode it for interpretability and age-proxy removal, accepting the AUC cost |
| **Crop page images to their content** before the vision reader (updated: vision is now only the fallback) | The server downscales large images, so small print on mostly blank pages became unreadable | Send full rendered pages | A little image processing per page; nothing measurable lost | Same 40 documents: field accuracy 145/200 (72.5%) on full pages vs 200/200 (100%) cropped; page accuracy 75% vs 100%. Judged by: field accuracy against the answer key. Still applies to every vision fallback call |
| **`qwen3.5:35b`** as the active model instead of `qwen3.5:latest` (updated: it now serves the vision fallback and the chat assistant, not the official decision) | The smaller model is preferred only when it is not worse; on 20 samples it was worse on validation | `qwen3.5:latest` (smaller) | Larger model, but on this server it was also faster (38 s vs 113 s per application); it raised one false pattern warning in 15 clean samples | Same 20 samples, full workflow: extraction 200/200 both, planted mismatches 5/5 both, false mismatch flags 0/15 both, validation 20/20 vs 17/19. Judged by: the E10 rule (smaller model only if within 5 points on extraction and validation and catching at least as many mismatches); `latest` was 10.5 points lower on validation. This reversed an earlier one-sample choice |
| **Remove the previous-default rows and column** from training | All 22,858 applicants with a previous default are labelled repaid, an artifact of the synthetic data; kept, the model would learn that a previous default lowers risk | Train on all 45,000 rows with the column | Half the data is unused for training; prior defaulters are handled by a critical rule instead of the model | Default rate in those rows: 0.0%; cleaned rows: 22,142, default rate 45.2%. Judged by: the target check and the dataset analysis |
| **Numbers only from code, never from a model** (updated for the snapshot and Kev) | A lending explanation must not contain a number the system didn't compute or read | Trust the model's text | Some correct-but-rephrased answers fail and get marked; descriptions of numbers are not checked, only the numbers | Step 8 now traces numbers to the snapshot (and Kev's scores); Kev's explanation is a template filled by code, so its numbers are correct by construction. On the 20 snapshots: validation passed for Kev 20/20, Mode A 20/20, A-tools 16/20 (Part K). Judged by: `validation.unsupported_numbers` |
| **Fixed workflow; no model chooses tools in the official path** (updated: the Coordinator's tool loop is now evaluation only) | Predictable order and a complete audit trail | An agent that decides which steps to run | Less flexibility; any new check is a code change | Every run's audit log lists the same steps in the same order; the interrupted-and-resumed case completed no step twice (Milestone 3 case 6) |
| **Kev 4B as the only official decision mode** (new) | The decision step is a fixed judgment on known facts, which a small local judgment model answers in seconds; the team's rule: if Kev is faster, Kev is the only official mode | Qwen with the case summary (Mode A), or the tool-calling Coordinator (A-tools) | Kev is more decisive: it referred 1 of 20 cases against Mode A's 7 of 20, so more cases reach the officer with a firm approve or deny. Kev writes no text, so its explanation is a template (which names no driver on approve and refer); when Kev is down there is no backup (refer, `KEV_UNAVAILABLE`) | **Speed:** median 2.89 s vs 43.43 s on the same 20 snapshots (15 times faster), slowest 3.32 s vs 76.46 s; Kev runs locally next to the worker, while Qwen goes over the network to the school server, outside the team's control. **Planted mismatches** not approved: Kev 5/5 (Mode A 5/5, A-tools 5/5). **Explanation panel** (three outside AIs, blind): Kev clarity 4.98, accuracy 5.00, usefulness 4.00, against Mode A 4.12, 5.00, 3.95. **Safeguards:** Kev uncertain (`KEV_UNCERTAIN`) or unavailable (`KEV_UNAVAILABLE`, `refer`) marks the case; critical flags mark it; output validation checks every number and reason code; and the officer decides every case. Judged by: the team's speed rule; the quality figures are reported for the team |
| **The decision reads only the case summary of a hashed snapshot** (new), instead of tools reading the database | Both modes, and every approval, start from the same facts; a re-run changes the hash and voids earlier approvals | Tool calling over live tables (Milestone 2) | The snapshot is larger than what a model asks for; a fact missing from the summary can't be used | Every recommendation stores the snapshot hash it came from; A-tools on the snapshot used 60 LLM calls on 20 cases vs 20 for Mode A, median 11.18 s vs 39.16 s. Judged by: Part K |
| **Text layer and OCR first, vision only as the fallback** (new) | Printed text read by code is exact, fast and free; the LLM is needed only where code fails | Qwen vision on every document (Milestone 2) | A parser per document type, which a new layout can break (then the fallback or the officer takes over) | All 50 documents of S01 to S25: text layer 240/240 fields, median 0.013 s per document; OCR 250/250, median 2.005 s; Qwen vision 250/250, median 3.433 s; documents needing the officer: 0/50 with the chain alone. Judged by: field accuracy against the answer keys (Part K) |
| **Outbox with idempotency keys and lookup before retry** (new) | An external action must happen exactly once, even if the worker dies mid-send or the confirmation is lost | Send directly from the decision handler and retry on error | One more table and a worker step; actions happen seconds after approval, not instantly | Milestone 3 cases: duplicate approval event → 1 loan; lost confirmation with the worker killed → 1 lookup, 1 loan, outbox `confirmed`; 3 failed sends → `failed`, Retry with the same key → 1 loan. Judged by: receiver counts |
| **Approvals bound to a content hash and an expiry, re-checked at execution** (new) | The officer must approve exactly what is sent, and an old approval must not run later | Approve the case, then send whatever the case holds when the worker runs | A re-run or edit forces a new approval; an approval expires after 72 h | Timeout case: an approval not executed in time was never executed, even after sending resumed (0 effects); a stale content hash was rejected (D2 test). Judged by: receiver counts and the state machine log |
| **In-place schema migration of the real `loans.db`** (new) | Phase 3 added states to the `applications.status` CHECK constraint (and a source to `flags`). Rule 24 allows recreating a table only if it and every table referencing it are empty; `applications` was empty but `audit_log`, which references it, held a row, so it couldn't be recreated | Recreate the table (refused by rule 24), or stop and ask (stop condition 3) | Uses SQLite's documented `writable_schema` procedure, which is easy to get wrong, so it is limited to *widening* a constraint (every existing row still satisfies the new one); narrowing on a table with data is refused | `db._update_in_checks`: a backup of the file first (`loans.pre-migration-20261104T090859Z.db`), no row read or changed, `schema_version` incremented, then `PRAGMA integrity_check` must return ok, or the migration raises. Tested on a copy of the real file first (integrity ok, the audit row intact, new states accepted, unknown states rejected, a second start changes nothing); on the real file the migration completed (it raises otherwise), and `PRAGMA integrity_check` on it returns ok (rechecked 2026-11-04) |
| **Outside AIs rated the explanations** (new) | A blind rating needs raters who didn't write the explanations and don't know which mode wrote each one | Only the team rates; or no rating | An exception to rule 15, decided by the team: the 60 K2 explanations and the case summaries of S01 to S20 were sent to three outside AIs for this rating only. Their judgments are AI judgments, not human ones | The samples are generated from the public dataset and are fictional; the summaries and explanations hold no name, gender or age (checked: the case summary prints neither). The workflow itself still sends applicant data only to the school server and Kev. Judged by: the team's decision |
| **The original samples stay unchanged** (new) | S01 to S20 are the inputs of every earlier result (Milestone 2 cases, the model comparison, K2); changing them would break the comparison | Regenerate the originals with realistic deposit patterns | Their bank statements always show 2 payroll deposits, so the 11 weekly and monthly samples get `PAY_FREQUENCY_INCONSISTENT` (a warning), which colors every result on those samples | `samples/originals.sha256`: all 41 files (40 documents and `answer_key.json`) reproduce byte for byte. New layouts and photos went into S21 to S25 with their own seed. The check itself is correct: S21 passes it and S23's planted employer mismatch is caught. Judged by: the recorded hashes |
| **Remove shadow mode** (new) | Kev is the only official decision mode, so the shadow Qwen call only added a second opinion on sampled cases | Keep sampled shadow mode (every 10th case) | No running agreement rate between Kev and Qwen; Kev's safeguards remain: Kev uncertain or unavailable marks the case, critical flags, validation, and the officer decides every case | Phase 3 cost run: the shadow call cost $0.000570 to $0.001906 per shadowed case and a median 42.4 s of worker time; without it processing fell from a median 20.7 s to 7.3 s (2026-11-30 cost run). Milestone 3 cases still 9 of 9. Judged by: the cost and latency measurements |
| **The d1 document check with code confirmation** (new) | A wrong document, another person's document or an unreadable page must be caught, and no model may reject on its own (rule 25) | Trust d1's answers alone; or code checks alone | One to two d1 requests per document (one per page; two images exceed its batch), a median 2.4 s per document; what code can't confirm is only a warning | `test_profiles/doc_check/`: all 10 slots as expected (T2 and T5 type, T3 name, T4 unreadable, T1 none); S01 to S25: no document flag on 50 correct documents. Judged by: `expected.json` and the false-alarm count |
| **MLflow over Phoenix** (new) | One local tool records the run traces and the evaluation scripts' results; its store is a local file, so tracing works with the UI stopped | Keep Phoenix (traces only) | A larger package; the MLflow UI shows more than the project uses | Tracing on: the run's trace with every step, Kev and d1 span, its id in the audit rows; off: no trace ids; MLflow unreachable: the run and a chat question completed. Judged by: the G test |
| **Several workers on SQLite** (new) | Applications in progress shouldn't wait for each other, and SQLite needs no server (rule 7) | One worker; or a database server | One writer at a time: every write must be a short transaction (one nested write deadlocked and was fixed); a database server stays planned for many workers | The five `doc_check` applications with 2 workers: every event processed exactly once, no "database is locked", the same results as with 1 worker; controls applied without losing or repeating an event. Judged by: the C2 and C3 tests |
| **Kev orders the queue only within rule tiers** (new) | Rules decide urgency that must never be outranked (failed actions, expiring approvals, overdue cases); Kev only orders equals | Order everything by Kev's score, or only by time waiting | Needs a Kev call per new snapshot (median 2.46 s); with any unscored case the whole queue falls back to rules | H5 test: S04 (0.84) above S06 (0.41) in one tier; an expiring approval on the lowest score (0.36) first; Kev stopped → "ordered by rules"; a refresh made no Kev call. Judged by: the H5 test |

## Rules and thresholds

| Flag | Condition | Severity | Where the limit came from |
|---|---|---|---|
| `INCOME_MISSING` | income zero, negative or missing | critical | Approved by the project owner (ratios can't be computed) |
| `PAYMENT_TO_INCOME_HIGH` | payment-to-income ≥ 0.10 | warning | Dataset analysis: default rate jumps from 53% to 87% (36-month term) |
| `LOAN_TO_INCOME_HIGH` | loan-to-income ≥ 0.25 | warning | Dataset analysis: default rate jumps from 50% to 87% |
| `CREDIT_SCORE_BELOW_MINIMUM` | credit score < 550 | critical | Dataset analysis: 74% default below 550 (600 would be stricter) |
| `PREVIOUS_DEFAULT_ON_FILE` | previous default = "Yes" | critical | Replaces the column removed from the model |
| `RATIO_INCONSISTENT` | form loan-to-income differs from calculated by > 0.02 | warning | Rounding allowance |
| `INCOME_MISMATCH` | pay stub income differs from stated income by > 15% | critical | Judgment call; not testable with this dataset |
| pattern flags | verified pattern-review finding | warning | LLM finding, kept only with valid evidence |

Thresholds live in `RULES` in `calculations.py` and change only with the project owner's
approval.

## Setup

Requirements: Python 3.11+ on Windows, macOS or Linux. No database server: SQLite is built in.

On Windows, clone into a short path such as `C:\loan_system`, or enable
[long path support](https://pip.pypa.io/warnings/enable-long-paths): Streamlit's package contains
deeply nested files, and in a deep folder `pip` fails with "No such file or directory" and
leaves Streamlit uninstalled.

```powershell
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

copy .env.example .env          # then fill in the values (never commit .env)
python load_data.py                          # once: loads 45,000 rows into loans.db
python scripts/train_ebm.py --check          # confirm loan_status = 1 means default
python scripts/train_ebm.py --target-means default   # train the main model (variant c, under a minute)
python scripts/make_samples.py --only-new    # samples/ is committed; this rewrites only S21 onward

# llama-server (llama.cpp) must be on the PATH: run.py starts Kev 4B and d1 2B with it

python run.py                                # starts everything; Ctrl+C stops everything
```

**The supervisor: `python run.py`.** One command, in one terminal, starts and watches every
process, in this order, each waiting for the one before:

1. **Kev 4B** (decision model): reused if `KEV_BASE_URL` already answers its `/health` (and then
   left running on exit); otherwise `KEV_COMMAND` is started and its health check awaited.
2. **d1 2B** (document check): the same with `D1_BASE_URL` and `D1_COMMAND`.
3. **The school server**: `/api/tags` must answer. If the active model isn't loaded (`/api/ps`),
   it is warmed in the background with one minimal request, and the time is logged.
4. **The permanent worker** (`worker-main`). Application workers start on demand (see "Workers").
5. **Streamlit**, then the dashboard opens in the default browser once it answers.
6. **The MLflow UI**, when `MLFLOW_ENABLED=true`.

Child processes start without console windows. Every line in the terminal starts with its
source and the time, and every startup step ends with `[success]` or `[failure]`, with the time it
took and, for a failure, the reason:

```
[run 21:48:01] Kev on :8000 [success] (2.0 s): already running at http://localhost:8000, reused (left running on exit)
[run 21:48:38] d1 on :8091 [failure] (4.0 s): port 8091 is taken by a program that doesn't answer d1's health check
[worker-main 21:48:05] worker-main running (every 2s, role main). Ctrl+C to stop.
[run 21:48:09] streamlit [success] (2.3 s): answers at http://localhost:8501
[run 21:48:09] startup summary:
[run 21:48:09]   d1 on :8091        [failure]  the document check is skipped
```

The startup summary lists every component and what a failure means: Kev, cases are recommended
`refer` with `KEV_UNAVAILABLE`; d1, the document check is skipped; the school server, the chat and
the vision fallback are unavailable; MLflow, no tracing. Only a Streamlit failure stops the
startup; everything else keeps running. Before starting Kev or d1, `run.py` also checks that the
command's `--port` matches the base URL's port, so a mistyped URL fails at once with that reason.
Streamlit's own log goes to the same terminal. The terminal takes no commands.

**Ctrl+C stops everything**: application workers finish or release their current event (a worker
still busy after `WORKER_STOP_GRACE_SECONDS`, default 30, is stopped and its event goes back to
pending), then every process `run.py` started is stopped and its port checked free. A Kev or d1
that was already running when `run.py` started keeps running. `python run.py status` (from a
second terminal) shows what answers and the supervisor's workers; `python run.py --no-browser`
starts without opening the browser. `run.py` reads `.env`; a variable set in the shell wins (for
example `DASHBOARD_PORT`, default 8501, or a `DATABASE_URL` pointing at a copy).

**Workers from a second terminal: `python workers.py`.** `status` (the permanent worker, each
application worker, the limit, the suggested number), `limit N` (or `limit auto`), `pause`
(start no new application worker), `resume`. Each records a control event, as the Operations page
does; the supervisor applies it within a second.

**The worker by hand.** `python worker.py` runs one worker that takes every event type (the
Milestone 3 test cases use it); `python worker.py --once` processes what is pending and exits.
Each cycle picks up JSON files dropped into `inbox/` (an `event_id`, the form, and the document
file names next to it; they are moved to `inbox/processed/`), fires the review-deadline and
approval-expiry timers, processes pending events, and sends due outbox actions. Without a running
worker, the dashboard still records events; they wait in the Operations page's "pending" count.

**The receiver.** No setup: `receiver.db` is created on first use (`RECEIVER_DATABASE_URL`).
Its effects are shown on the Operations page; faults for tests are set in code
(`receiver.set_faults(fail_next=…, delay_seconds=…, lose_confirmation_next=…)`).

**MLflow (optional).** Set `MLFLOW_ENABLED=true` in `.env`; `python run.py` then starts the MLflow
UI (http://localhost:5000) and every process records traces in the local store (`mlflow/`,
git-ignored). Leave it `false` to run without tracing.

**Tests and evaluation** (each works on a copy of `loans.db` and a fresh `receiver.db`; the real
files only get read):

```powershell
python eval/run_m3_cases.py      # the nine Milestone 3 cases, with real worker processes (about 10 minutes)
python eval/speed_test.py        # Kev vs Qwen on the decision step, 20 snapshots
python eval/compare_m3.py        # extraction methods; decision modes A, B and A-tools; blind explanations
python eval/run_query_eval.py    # query_data on the 20 questions in eval/query_questions.json
python eval/cost_model.py        # measured quantities and the cost model (docs/production.md)
python eval/run_cases.py         # the Milestone 2 cases
```

**Connecting the school server.** In `.env`, set `LLM_BASE_URL` to the server address (for
example `https://server:11434`), `LLM_API_KEY` to your key, and the model names
(`LLM_MODEL`, `LLM_MODEL_FINAL`, `LLM_MODEL_ACTIVE`). `LLM_NUM_CTX` (default 32768) and
`LLM_TIMEOUT_SECONDS` (default 120) apply to every call. The server must speak Ollama's API
(`/api/tags`, `/api/chat`) with `Authorization: Bearer <key>`. The server's certificate doesn't
verify, so the client skips the certificate check for that host only. Without the server, the
workflow still runs: only the vision fallback is skipped (unread fields stay `needs_review`), and
the chat assistant is unavailable.

**Settings** (in `.env`, documented in `.env.example`):

| Setting | Value | Meaning |
|---|---|---|
| `APPROVAL_EXPIRY_HOURS` | 72 | An approval can't be executed after this |
| `REVIEW_DEADLINE_HOURS` | 48 | A case waiting longer for review is escalated |
| `SECOND_APPROVAL_ABOVE` | 25000 | Loans above this amount need a senior officer's approval too |
| `RECEIVER_MAX_ATTEMPTS` | 3 | Send attempts per external action before escalating |
| `EXTRACTION_MODE` | `hybrid` | `hybrid`: Qwen vision is the fallback; `no_llm`: the officer is |
| `DECISION_MODE` | `kev` | The only official decision mode |
| `KEV_BASE_URL` | `http://localhost:8000` | Kev 4B, local |
| `KEV_COMMAND` | `llama-server -hf ggml-org/Kev-4B-GGUF:Q8_0 --port 8000` | How `run.py` starts Kev |
| `D1_BASE_URL` | `http://localhost:8080` | d1 2B, local |
| `D1_COMMAND` | `llama-server -hf LiquidAI/d1-2B-GGUF:Q8_0 --port 8080` | How `run.py` starts d1 |
| `DOC_CHECK_THRESHOLD` | 0.7 | A d1 answer counts only at or above this score |
| `WORKERS_LIMIT` | `auto` | Most application workers at once: `auto` (from the computer's resources) or a whole number |
| `LLM_KEEP_ALIVE` | `10m` | `keep_alive` sent with every school-server request |
| `LLM_VERIFY_SSL` | `false` | `false` turns the certificate check off for the school server's session only |
| `KEV_ATTENTION_THRESHOLD` | 0.7 | A case "needs attention" when a Kev priority score reaches this |
| `DUE_SOON_HOURS` | 4 | A deadline closer than this counts as "due soon" |
| `WAITING_WARN_SHARE` | 0.75 | Oldest waiting time turns amber at this share of the review deadline |
| `MLFLOW_ENABLED` | `false` | Tracing to a local MLflow |
| `MLFLOW_PORT` | 5000 | Local MLflow UI |

Every `*_HOURS` duration can be overridden with `*_MINUTES` or `*_SECONDS` for tests. Optional
limits with their defaults (`KEV_TIMEOUT_SECONDS` 60, `D1_TIMEOUT_SECONDS` 120,
`LOCAL_MODEL_START_SECONDS` 120, `WORKER_STOP_GRACE_SECONDS` 30, `WORKER_POLL_SECONDS` 2,
`EVENT_CLAIM_TIMEOUT_MINUTES` 15, `RECEIVER_RETRY_DELAY_SECONDS` 2) and folders (`INBOX_DIR`,
`UPLOADS_DIR`, `STAGING_DIR`, `REPORTS_DIR`, `MLFLOW_TRACKING_URI`) are listed in `.env.example`.

`scripts/make_samples.py` wrote the 20 original fictional pay stubs and bank statements (5 with a planted
income mismatch) and `answer_key.json`; `--only-new` writes S21 onward and
`answer_key_new.json` without touching them. `eval/run_cases.py` needs them (see
[`eval/README.md`](eval/README.md)). `INTERRUPTED_AFTER_MINUTES` (default 15) sets when a stalled
run counts as interrupted.

`loans.db`, `receiver.db`, `.env`, `models/`, `models_experiments/`, `uploads/`, `inbox/`,
`staging/`, `reports/`, the MLflow store and any CSV are git-ignored; everyone who clones the project loads the data and
trains the model themselves. `samples/` (fictional documents marked SAMPLE) is committed.

## Responsible use

- **Synthetic data.** The dataset and the sample documents are generated; the accuracy figures
  describe this prototype on that data.
- **Debt-to-income.** The dataset has no existing-debt column, so loan-to-income and
  payment-to-income stand in for debt-to-income; payment-to-income covers the new loan's payment
  only.
- **Assumed term.** With no term given, payments assume 36 months, and the assumption is stored
  with each result.
- **Demographics are never used for decisions.** Gender and age are excluded from the model and
  appear only in the fairness report and the Borrower insights tab. Employment experience and
  credit history length, which track age closely, were removed from the model as well. Other
  features can still carry some age signal; the fairness report checks the outcome by age band.
- **The LLM can misread a document**, so code validates every extraction and number, the
  gatekeeper marks uncertain cases, the officer can verify fields against the documents, and the
  officer decides.
- **The LLM never produces a number and never decides.** Numbers come from extraction, the
  calculator, the rules or the model; recommendations are suggestions.
- Applicant documents and data go only to the configured school server and the local Kev
  and d1 services; MLflow, when enabled, runs locally and records no document images or keys.

## Next steps

Next implementation priorities, in order:
1. **Validation on real data:** real applicants, real scanned documents, real core banking
   systems and measured officer review times, to measure the extraction accuracy, the model's
   AUC, Kev's agreement with Qwen and the timings outside the generated samples.
2. **Kev's explanation for approve and refer:** list the top risk drivers and protective factors
   in every Kev explanation, not only under "Principal reasons if the decision is adverse", then
   rate Kev's 20 explanations again. Reason: in the panel rating (Evaluation), 9 of Kev's 20
   explanations named no driver at all (all 7 approves, the 1 refer and 1 deny), and Kev's
   usefulness was 3.29 on approve and 2.67 on refer against 4.53 on deny.
3. Review the cases where Kev and Qwen disagreed in Part K (6 of 20).
4. Harder documents: real scans, other layouts and borderline income gaps (10 to 20%), to test
   the parser and the vision fallback beyond the 25 generated samples.
5. A database server when several workers run at once (event claiming is already safe for it).
6. Replace the substitute ratios with true debt-to-income once existing-debt data is available
   (for example from a credit bureau connection), and validate the model on real loan outcomes.

**Governance** (next steps; nothing below is built yet):
- **Officer sign-in:** each officer signs in with a name, role and password (stored hashed), and
  page 4 takes the role from the sign-in instead of a name chosen on the page.
- **Two different approvers above the limit:** for loans above `SECOND_APPROVAL_ABOVE`, require
  approvals from two different people, at least one of them a senior officer, instead of counting
  a senior's approval as both.
- **No self-approval:** reject a second approval from the same officer.
- **Escalation policy for low-confidence recommendations:** decide whether overruling a Kev
  recommendation below the 0.7 confidence line should escalate, and report the escalation rate on
  the Operations page.



## Project status

**Done.** Phase 1: data, database, calculations, EBM, dashboard. Phase 2 and 2b (Milestone 2):
model variant c, the LLM layer, interrupted-run recovery, invalid-output retries, Re-run checks,
the evaluation script. Phase 3 (Milestone 3): run ids and token logging, the state machine, the
simulated receiver, events and the worker, human oversight with approvals, the outbox, the
Milestone 3 cases and the Operations page, the extraction chain and consistency checks, the
decision modes with Kev as the official mode, Kev queue priority, `query_data`, optional
tracing, the Part K comparisons, and the production and cost write-up
([`docs/production.md`](docs/production.md)). Phase 4 (before Milestone 4): the supervisor
(`run.py`) with startup logs and one Ctrl+C, `keep_alive` and the warm-up, shadow mode removed,
the worker swarm and bulk intake, the chat panel (concurrent tools, tools used, model chips), the
review tool, the d1 document check, MLflow tracing, and the model benchmarks
([`docs/benchmarks.md`](docs/benchmarks.md)).

**Planned:** see Next steps.

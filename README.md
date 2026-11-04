# Loan Decision Support System

A prototype that helps a loan officer review loan applications. It reads the applicant's pay
stub and bank statement (text layer, then OCR, then a vision LLM only for what those can't
read), runs the financial calculations and rule checks in
plain code, estimates the probability of default with an Explainable Boosting Machine (EBM), and
has an LLM write a recommendation from those results through read-only tools. Everything is
stored in a serverless SQLite database and shown in a Streamlit dashboard.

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
- **Pattern review:** an LLM looks for inconsistencies across documents; code keeps only findings
  whose cited document fields exist.
- **Risk Scorer:** an EBM gives a default probability and each feature's contribution, shown as
  a waterfall from the baseline to the applicant's score.
- **Decision Coordinator:** an LLM writes a recommendation (approve, deny or refer) by calling
  five read-only tools; code validates the output, including every number in the explanation.
- **Review Gatekeeper:** marks cases for additional review (critical flags, failed validation,
  unverified extraction, low confidence, LLM errors). Every case goes to the officer.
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
  T(["Trigger: loan officer submits the form<br/>+ pay stub + bank statement on page 3"]):::human
  T --> S1["1 · Completeness check<br/>CODE · start_application"]:::code
  S1 -->|"a document missing, or not PDF/PNG/JPG, or over 10 MB"| X1(["STOP · stopped_incomplete<br/>missing items listed"]):::endst
  S1 -->|"complete"| S2["2 · Document Reader: text layer (pdfplumber)<br/>or OCR (RapidOCR) → parser · CODE"]:::code
  S2 --> S3["3 · Extraction validation<br/>CODE · checks fields, computes annual income"]:::code
  S3 -->|"a required field missing or failing,<br/>EXTRACTION_MODE=hybrid and LLM answers"| V["Vision fallback for those fields<br/>LLM · JSON schema · thinking off · 1 retry"]:::llm
  V --> S3
  S3 -->|"still failing, or no_llm, or LLM down"| NR["field needs_review<br/>(the officer confirms or corrects)"]:::code
  NR --> S4
  S3 --> S4["4 · Financial Calculator<br/>CODE · run_calculations"]:::code
  S4 --> S5a["5a · Rule checks + consistency checks<br/>CODE · check_rules, consistency.check"]:::code
  S3 --> S5b["5b · Pattern review<br/>LLM · JSON schema · thinking on"]:::llm
  S5b --> S5c["5c · Evidence check<br/>CODE · check_finding"]:::code
  S5c -->|"cited document or field missing,<br/>or a number not in the data"| DROP["finding discarded and logged"]:::code
  S5c -->|"evidence valid"| PF["warning flag, source pattern"]:::code
  S5a --> S6["6 · Risk Scorer<br/>ML · EBM probability + contributions"]:::ml
  PF --> S6
  S6 --> S7["7 · Decision Coordinator<br/>LLM · tool-calling loop · thinking on"]:::llm
  S7 -->|"8 tool calls reached"| LIM["stop the loop<br/>TOOL_CALL_LIMIT_REACHED"]:::code
  LIM --> S8
  S7 --> S8["8 · Output validation<br/>CODE · validate_recommendation"]:::code
  S8 -->|"schema or reason-code failure · 1 retry of the final answer"| S7
  S8 -->|"still failing after 1 retry, or a number<br/>not from a tool, or inconsistent"| VF["recommendation kept visible<br/>VALIDATION_FAILED"]:::code
  VF --> S9
  S8 -->|"passed"| S9["9 · Review Gatekeeper<br/>CODE · gatekeeper"]:::code
  S6 -.->|"LLM unavailable"| S9
  S7 -.->|"LLM error after 1 connection retry"| S9
  S9 -->|"any critical flag, failed validation, needs_review,<br/>confidence below 0.7, call limit, or LLM error"| MK["marked for additional review<br/>reasons listed"]:::code
  MK --> S10
  S9 -->|"none of these"| S10["10 · Loan officer review · status in_review<br/>HUMAN · final decision"]:::human
  S10 -->|"corrects a field, then Re-run checks"| S3
  S10 -->|"approve"| E1(["approved · human confirmed"]):::endst
  S10 -->|"deny + at least one reason code"| E2(["denied · human confirmed"]):::endst
  S10 -->|"request information"| E3(["pending_applicant"]):::endst
  INT{{"Run stopped partway: status not final, not in_review,<br/>no activity for 15 minutes · interrupted_runs"}}:::code
  INT -->|"officer: Resume (once per click)"| RES["continue from the first missing step<br/>CODE · continue_application"]:::code
  RES -.->|"for example, at step 4"| S4
  INT -->|"officer: Mark as stopped"| X2(["stopped_incomplete<br/>reason INTERRUPTED"]):::endst
  classDef code fill:#e6eef8,stroke:#2f5d8a,color:#1f4670
  classDef llm fill:#fdf0dc,stroke:#b07415,color:#5c3800
  classDef ml fill:#e3f3ef,stroke:#2b7a68,color:#1d5c4f
  classDef human fill:#efe9f8,stroke:#6a4fa0,color:#4d327a
  classDef endst fill:#f8e7ea,stroke:#a33a52,color:#7d2235
```

**How the workflow is controlled.** Steps 1 to 9 run as a fixed sequence in code
(`workflow.continue_application`), and every branch above is an `if` in code with the condition
shown. The only place a model chooses what to do next is the Decision Coordinator inside step 7,
which picks among five read-only tools for at most 8 calls. Lending needs a predictable,
auditable order: every application passes the same checks in the same order, and the audit log
shows exactly which ran. Letting a model choose tools adds value only where it gathers evidence
for its explanation; it can't skip a check, reorder steps, or change a result.

**Branch conditions**

| Branch | Exact condition | Checked by | Outcome |
|---|---|---|---|
| Incomplete application | A required document is missing, or a file is not PDF/PNG/JPG by its signature, over 10 MB, or an unreadable PDF | `workflow.start_application`, `documents.save_document` | `stopped_incomplete`, missing items listed; nothing scored |
| LLM unavailable | `GET /api/tags` fails, or LLM steps are turned off | `llm.available`, `workflow.continue_application` | Steps 2, 5b and 7 skipped; `LLM_UNAVAILABLE` |
| Connection retry | Timeout or connection error on an LLM call | `llm.chat` | 1 retry; then `LLMError` (recorded as an LLM error) |
| Text layer or OCR | A PDF whose every page has at least 40 characters of text uses the text layer; anything else (a scan, a PNG or JPG) is OCR'd | `extraction._read_lines` | `method = text` or `ocr` |
| Vision fallback | After the parser, a required field is null or fails a step 3 check, `EXTRACTION_MODE=hybrid`, and the LLM answers | `extraction.extract_document` | Qwen vision reads the document; only the failing fields take its values (`method = vision`) |
| Vision retry | The vision reply has a fixable problem: invalid JSON, missing field, wrong type, pay period not in the list, non-ISO date, page out of range | `document_reader.fixable_problems` | 1 retry quoting the problems |
| Field needs review | A field still fails step 3 after the fallback, or `EXTRACTION_MODE=no_llm`, or the LLM is down | `document_reader.validate` | `needs_review` on the field ("left for the officer"); `EXTRACTION_NEEDS_REVIEW` at the gatekeeper |
| Consistency flag | Payroll deposits per month outside 55 to 125% of stated monthly income; payroll deposit count outside the range the pay frequency allows over the statement period; an employer named in the deposits differs from the pay stub's | `consistency.check` | `warning` flag, `source = consistency` |
| Rule flags | The conditions in "Rules and thresholds" | `calculations.check_rules` | Warning or critical flags |
| Finding discarded | A cited document or field doesn't exist, no evidence, or the description states a number not in the data | `pattern_review.check_finding` | Discarded and logged; kept findings are warning flags |
| Invalid tool call | Unknown tool name, an argument other than `application_id`, or another application's id | `coordinator.run_tool` | Error returned to the model; counts toward the limit |
| Tool-call limit | 8 tool calls reached | `coordinator.coordinate` | Loop stops; final answer still requested; `TOOL_CALL_LIMIT_REACHED` |
| Final-answer retry | Step 8 reports a `SCHEMA` or `REASON_CODE` failure on the first attempt | `validation.fixable_failures` | 1 retry quoting the failures |
| Validation failed | After the retry: schema or reason-code failure, a number not from a tool, approve with a critical flag or probability ≥ 0.5, or deny with no flags and probability < 0.2 | `validation.validate_recommendation` | Recommendation kept visible; `VALIDATION_FAILED: …` |
| Marked for review | Any critical flag, failed validation, a field needing review, confidence below 0.7, the tool-call limit, or an LLM error | `validation.gatekeeper` | `marked_for_additional_review`, reasons listed; always `in_review` |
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
| 4 Financial Calculator | Code | Loan-to-income, monthly payment (36 months if no term), payment-to-income. |
| 5a Rule and consistency checks | Code | Seven rules (see below); `INCOME_MISMATCH` compares stated income with the pay stub. Consistency checks (`consistency.py`): deposits vs stated income, pay frequency vs deposit pattern, employer name across documents; `warning` flags with `source = consistency`. |
| 5b Pattern review | LLM | Looks across the extracted fields and the form for inconsistencies. |
| 5c Evidence check | Code | Keeps a finding only if every cited document and field exists and its description states no number absent from the data. Kept findings become `warning` flags; the LLM can't create critical flags. |
| 6 Risk Scorer | ML | The EBM's default probability and per-term contributions. |
| 7 Decision Coordinator | LLM | Reads the stored results through five tools (at most 8 calls) and writes a recommendation, reason codes, a short explanation and a confidence. The answer's JSON schema lists this application's allowed reason codes as an `enum`. |
| 8 Output validation | Code | Schema, allowed reason codes (a second safeguard behind the enum), every number in the explanation traced to a tool result, and consistency (no approve with a critical flag or probability ≥ 0.5; no deny with no flags and probability < 0.2). A schema or reason-code failure gets **one retry** of the final answer with the failures quoted; if it fails again, the recommendation stays visible and the case is marked `VALIDATION_FAILED`. Number and consistency failures are not retried. |
| 9 Review Gatekeeper | Code | Marks the case for additional review when any trigger applies and lists the reasons. Sets the status to `in_review`. |
| 10 Officer review | Human | Confirm or correct extracted fields (`verified_by_human`), optionally **Re-run checks** (steps 3 to 9 again with the corrected values, new rows added, old rows kept, changes logged), then approve, deny (reason codes required) or request information. The decision is recorded in `officer_reviews` and the audit log. |

If the LLM server is unavailable, the application is still saved with calculations, rule checks
and the risk score, recommended `refer`, and marked `LLM_UNAVAILABLE`.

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
  processing --> escalated: workflow_escalated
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
| `processing` | `workflow_escalated` | `escalated` | steps 1 to 9 finished and the decision modes disagree (shadow mode) |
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
| The Coordinator's answer and the validation result | `audit_log` (`recommendation written`, `output_validation`) |
| Recommendation and review marking | `recommendations` |

**How progress and errors are tracked.** `applications.status` is `submitted` while a run is in
progress and becomes `in_review` at the gatekeeper (or `stopped_incomplete` at step 1).
`applications.current_step` is saved as each step starts, so it shows where a run stopped. Every
step commits its results together with an `audit_log` row as soon as it finishes; every LLM
call, tool call and failure (`LLM steps skipped`, `pattern review failed`, `coordinator failed`)
is also an audit row.

**What happens when a run stops partway.** Steps that finished stay saved, with their files and
audit rows. A step that was cut off saves nothing (its results and audit rows are written in one
transaction), so it runs again in full on Resume. The Document Reader commits one document at a
time. `workflow.continue_application()` checks each step against the current run (saved rows and
audit rows) and runs only the missing ones; the same function serves a fresh run, a Resume and a
Re-run after a correction. If a resumed run is interrupted again, it shows as interrupted again;
Resume never loops on its own.


## Events and the worker

The dashboard never performs an external action: it only records **events**. A separate process,
the **worker** (`python worker.py`), applies them. Event sources:

| Source | Event | How it arrives |
|---|---|---|
| New application | `application_submitted` | A JSON file plus its documents dropped into `inbox/` (a simulated webhook; the file carries an `event_id`), or page 3, which stores the uploads and records the event |
| Reviewer | `review_decision`, `notice_approval`, `rerun_checks`, `resume_run`, `mark_stopped` | Page 4 |
| Operations | `cancel_action`, `retry_action`, `pause_sending`, `resume_sending` | The Operations page |
| Timers | `review_deadline`, `approval_expired` | Checked by the worker every cycle |
| Receiver | `receiver_confirmation` | Recorded when the receiver confirms an action (directly or by lookup) |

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
  `EVENT_CLAIM_TIMEOUT_MINUTES`. A new-application event finds the application it already
  created (`applications.source_event_id`) and continues it from its first missing step, so
  nothing is created or done twice.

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
- the review deadline (`REVIEW_DEADLINE_HOURS`) passes;
- the two decision modes disagree in shadow mode.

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

## How the LLM uses tools

```mermaid
sequenceDiagram
  autonumber
  participant C as Orchestrator (code)
  participant M as LLM (school server)
  participant T as Tools (code)
  participant D as Database
  C->>M: Rules + "Recommend for application 42" + 5 tool definitions
  M->>C: Tool call: get_application(42)
  C->>C: Check tool name and id
  C->>T: Run get_application(42)
  T->>D: Read application, applicant, extracted fields (current run)
  T-->>C: Result as JSON
  C->>D: audit_log row (actor: model)
  C->>M: Tool result
  Note over C,M: Repeats for run_calculations, check_rules,<br/>get_pattern_findings and score_risk (8 calls at most)
  M->>C: No more tool calls
  C->>M: "Give your final answer" + JSON schema (reason codes as an enum, no tools)
  M->>C: Final answer: recommendation, reason codes, explanation, confidence
  C->>C: Step 8 validation
  alt schema or reason-code failure (first attempt)
    C->>M: The failures quoted + "give the corrected answer" (attempt 2)
    M->>C: Corrected final answer
    C->>C: Step 8 validation again
  end
  C->>D: Save recommendation, validation result and attempts
```

**Decision Coordinator tools**

| Tool | Returns | Wraps |
|---|---|---|
| `get_application` | Form data, loan request, the applicant's earlier applications, documents with extracted fields, page numbers and `needs_review` markers | Database read |
| `run_calculations` | Loan-to-income, monthly payment, payment-to-income, with inputs and assumptions | `run_calculations()` |
| `check_rules` | Rule flags with value and limit, every rule limit (`RULES`), and the documented income used | `check_rules()` with `documented_income` from extraction |
| `get_pattern_findings` | Verified pattern findings with the fields they cite | Results of step 5b/5c |
| `score_risk` | Default probability, baseline, contributions, top drivers and protective factors, model version, and the policy thresholds (0.5 high risk, 0.2 for a deny without flags) | `RiskScorer.score()` |

**Assistant chat tools** (the panel on every page)

| Tool | Returns |
|---|---|
| `get_application` | Same as the Coordinator's tool |
| `get_recommendation` | The stored recommendation, validation result and review reasons |
| `score_risk` | Same as the Coordinator's tool (stored result) |
| `portfolio_stats` | Count and default rate for one variable from a fixed list, optionally split by a second; a fixed query in code, never model-written SQL |
| `explain_feature` | The shape-function summary for one model feature, from the model's `.json` |
| `get_rules` | The `RULES` thresholds and what each flag means |

**Tool design rules**

- **Only `application_id`.** Coordinator tools take nothing else, so the model can't feed its own
  numbers into a calculation; every number it sees comes from code. On pages 3 and 4 the
  assistant's application tools use the application on screen.
- **Stored results.** Tools read what the workflow saved. If a result is missing, the tool
  computes it with the same function, saves it and returns it.
- **Read-only.** Tools never write decisions or change an application's status.
- **Reason codes are an enum.** The final-answer schema is built per application: its
  `reason_codes` may only be this application's flag codes, its `MODEL_DRIVER:<term>` codes and
  the general reasons. The school server enforces it: told to use two invented codes, both models
  returned only allowed codes (3 of 3 trials each), while without the enum they copied the
  invented codes every time. Step 8 checks the codes again. The enum guarantees a valid code,
  not a fitting one: a model pushed toward an invalid code picks some allowed code instead.
- **Retry limits.** Connection or timeout errors: 1 retry per call. Invalid output (Document
  Reader reply, Coordinator final answer): 1 retry with the error message. So no call is
  attempted more than twice for either reason. Every attempt is an audit row with its attempt
  number and, for a retry, the error that caused it.
- **Bounded.** The orchestrator checks every call (known tool, the current application only);
  anything else returns an error to the model and counts toward the limit: **8 calls** for the
  Coordinator, **6** per assistant question. Every LLM call and tool call writes an `audit_log`
  row with actor `model` (model name, purpose, duration, tool calls), never the API key or
  document images.
- **Numbers are checked.** Code compares every number in the Coordinator's explanation, a pattern
  finding or an assistant answer with the tool results (allowing normal rounding). A failed
  Coordinator check marks the case for review; a failed assistant answer is shown with a warning.

## Architecture

```mermaid
flowchart LR
  subgraph UI["Streamlit dashboard (app/)"]
    P1["1 Portfolio overview"]
    P2["2 Model"]
    P3["3 Score an applicant"]
    P4["4 Officer review queue"]
    P5["5 Audit log"]
    CHAT["Assistant chat panel<br/>assistant.py"]
  end
  subgraph WF["Workflow (code)"]
    W["workflow.py<br/>steps 1 to 9, resume, re-run"]
    DR["document_reader.py"]
    PR["pattern_review.py"]
    CO["coordinator.py"]
    VA["validation.py"]
    CA["calculations.py"]
    RS["risk_scorer.py"]
  end
  LLMC["llm.py<br/>one client, retries, audit"]
  SRV[("School LLM server<br/>Ollama API")]:::external
  MOD[("models/<br/>EBM .pkl + .json")]
  subgraph DB["SQLite: loans.db"]
    HL[("historical_loans")]:::simulated
    APPT[("applicants · applications<br/>documents · extracted_fields")]
    RES[("calculations · flags · risk_scores<br/>recommendations · officer_reviews")]
    AUD[("audit_log<br/>append-only")]
  end
  UP[("uploads/<br/>applicant files")]
  KAG["Kaggle dataset<br/>synthetic"]:::simulated
  SAM["make_samples.py → samples/<br/>generated documents"]:::simulated
  EV["eval/run_cases.py<br/>on a database copy"]
  BUREAU["Credit bureau connection"]:::planned
  SCANS["Real scanned documents"]:::planned
  P3 --> W
  P4 --> W
  CHAT --> LLMC
  W --> DR & PR & CO & VA & CA & RS
  DR & PR & CO --> LLMC
  LLMC --> SRV
  RS --> MOD
  W --> APPT & RES & AUD
  W --> UP
  P1 --> HL
  P2 --> MOD
  P5 --> AUD
  KAG -->|"load_data.py"| HL
  HL -->|"train_ebm.py"| MOD
  SAM --> EV
  EV --> W
  BUREAU -.-> W
  SCANS -.-> DR
  subgraph LEGEND["Legend"]
    LA["built and in use"]
    LB["simulated"]:::simulated
    LC["planned, not built"]:::planned
    LD[("external service")]:::external
  end
  classDef simulated fill:#fff7e0,stroke:#b07415,stroke-dasharray: 6 3,color:#5c3800
  classDef planned fill:#f2f2f2,stroke:#898781,stroke-dasharray: 2 3,color:#52514e
  classDef external fill:#e3f3ef,stroke:#2b7a68,color:#1d5c4f
```

Dashed orange boxes are simulated (the synthetic Kaggle dataset and the generated sample
documents); dotted grey boxes are planned and not built (a credit bureau connection, real scanned
documents).

```
loan_system/
├── db.py               SQLAlchemy models, get_engine() (SQLite settings, triggers), load_historical(), log()
├── calculations.py     Financial Calculator and rule checks (RULES)
├── train_ebm.py        Target check, EBM training, fairness report, graph data for the Model page
├── risk_scorer.py      RiskScorer and latest_model_path()
├── llm.py              The one client for the school LLM server (Ollama API)
├── documents.py        Document storage (uploads/<application_id>/), SHA-256, page rendering
├── document_reader.py  Workflow steps 2 and 3
├── pattern_review.py   Workflow steps 5b and 5c
├── coordinator.py      Workflow step 7: tools and the bounded tool-calling loop
├── validation.py       Number check, step 8 output validation, step 9 gatekeeper
├── workflow.py         Steps 1 to 9 in order, used by the dashboard and the evaluation
├── assistant.py        The chat assistant and its read-only tools
├── state_machine.py    Application states and allowed transitions
├── receiver/           Simulated external systems (notice service, core banking), own receiver.db
├── make_samples.py     Fictional test documents and an answer key (samples/)
├── eval/               run_cases.py (evaluation on a database copy), README, results/
├── load_data.py        Loads the Kaggle dataset into loans.db (provided)
├── app/Home.py, app/shared.py, app/pages/1_…5_…   The Streamlit dashboard
├── models/             Trained models (git-ignored)
├── models_experiments/ Experiment models (git-ignored)
├── uploads/            Applicant documents (git-ignored)
├── samples/            Generated sample documents (git-ignored)
└── requirements.txt, .env.example
```

**Simulated receiver.** `receiver/` stands for two outside systems, a notice service and a core
banking system, with its own SQLite file (`receiver.db`, git-ignored, `RECEIVER_DATABASE_URL`).
Nothing else reads that file: the project calls `send_notice(key, payload)`,
`book_loan(key, payload)` and `lookup(key)`, as it would call real services. Every request
carries an idempotency key; a key already processed returns the original result with no second
effect. Failures can be injected (`set_faults`): fail the next N requests, add a delay, or
process a request but lose its confirmation. The Operations page shows what the receiver has
done.

**The 11 tables** (one SQLite file, `loans.db`)

| Table | Holds |
|---|---|
| `historical_loans` | The 45,000-row training dataset, loaded by `load_data.py` |
| `applicants` | One row per person (latest profile); age and gender are stored for fairness checks only |
| `applications` | One row per loan request, with status and current workflow step |
| `documents` | File path, original name, type, size, SHA-256 and page count (not the file) |
| `extracted_fields` | Each extracted value with its page, the model, `needs_review` and `verified_by_human` |
| `calculations` | Each metric with its inputs, formula and assumptions |
| `flags` | Rule and pattern flags with severity and evidence |
| `risk_scores` | Model version, default probability and every term's contribution |
| `recommendations` | approve/deny/refer, reason codes, explanation, confidence, validation result, review marking and reasons |
| `officer_reviews` | The officer's decision: the only place a final decision is recorded |
| `audit_log` | Every action by code, model, tools and officers; append-only (ORM guard and SQLite triggers) |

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

### Test cases

The three cases the Milestone 2 requirement asks for come first.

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

`eval/run_m3_cases.py` runs eight cases, each on its own copy of `loans.db` and a fresh
`receiver.db`, with real worker processes (killed and restarted where the case says so) and, for
the restart case, a real Streamlit server opened in a headless browser. Results:
[`eval/results/2026-11-04/m3_cases.md`](eval/results/2026-11-04/m3_cases.md) (decision step:
Qwen; the cases are run again with Kev in Part H).

| Case | Demonstrates | Verified by | Actual | Result |
|---|---|---|---|---|
| Approved run | Review completes; the approved actions occur | Receiver: exactly 1 loan, 1 approval notice | Case `completed`; 1 loan, 1 approval notice | pass |
| Rejection | Action withheld; correct state | 0 loans; 1 adverse notice after its approval; `completed` | After the denial `denied` and no effect; after the notice approval 1 adverse notice, 0 loans, `completed` | pass |
| Timeout | Unreviewed case escalates; expired approval isn't executed | `escalated`, then `expired`; 0 effects | Deadline (5 s in the test) → `escalated`; approval while sending was paused expired (4 s) → `expired`; after sending resumed still 0 effects | pass |
| Duplicate event | Same inbox event and same approval event twice | One application, one approval, exactly 1 loan | 1 application; the second approval event counted as a duplicate; 1 loan | pass |
| Lost confirmation | Booking processed, confirmation lost; worker killed and restarted | Lookup by key; still exactly 1 loan; outbox `confirmed` | Killed while the booking was `unconfirmed`; after the restart 1 lookup, `confirmed` after 1 attempt; 1 loan | pass |
| Interrupted and resumed | Worker killed mid-workflow | Resumes from saved state; no step twice | Killed during pattern review; restarted worker reclaimed the event; `in_review`; no step completed twice | pass |
| Pending review survives a restart | Worker and dashboard stopped and restarted | Same proposed action and snapshot hash; approval after the restart executes; 1 loan | Still `in_review`, content and snapshot hashes unchanged; the approval executed; 1 loan | pass |
| Second approval | Loan above the limit | Waits for the senior officer; booked only after both approvals | $30,000: `awaiting_second_approval` with 0 loans after the loan officer; `completed` with 1 loan after the senior officer | pass |

Durations are shortened for the timeout case (`REVIEW_DEADLINE_SECONDS`,
`APPROVAL_EXPIRY_SECONDS`); every duration setting has seconds and minutes overrides for tests.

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

**Decision (E10 rule from `CLAUDE2.md`): `qwen3.5:35b`**, set as `LLM_MODEL_ACTIVE`. The smaller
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

`make_samples.py` builds the test documents from `historical_loans`. Everything below is read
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
  never change; `python make_samples.py --only-new` writes only these. S21 to S23 use a
  **different layout** (other labels and order: "Payment date", "Pay schedule: Every two weeks",
  "Gross earnings" with this-period and year-to-date columns, a one-page statement with
  "Beginning balance", "Deposits and credits", month-name dates and deposits naming the payer;
  deposits are net pay and fit the pay frequency). S23's deposits name another employer (a
  planted `EMPLOYER_NAME_INCONSISTENT`). S24's pay stub and S25's bank statement are
  **photo-like images** (rotated 1.2° and −1.5°, noise, lower contrast, slight blur; JPEG and
  PNG). Their answers are in `samples/answer_key_new.json`; `answer_key.json` is untouched.
  `samples/originals.sha256` records the SHA-256 of every original file (S01 to S20 and
  `answer_key.json`); a full regeneration reproduces all 41 byte for byte.
- **Limitations.** Generated documents: the photo-like images are simulated, not real scans;
  there are only two layouts per document type; and every planted income gap is 20% or more,
  far above the 15% limit, so no sample tests a borderline case.

## Step contracts

| Step | Input | Operation or responsibility | Output | Validation and failure behavior |
|---|---|---|---|---|
| 1 Completeness check | Form fields (`full_name`, `person_income`, `person_education`, `person_home_ownership`, `loan_amnt`, `loan_intent`, `loan_int_rate`, `credit_score`, `previous_loan_defaults_on_file`; optional `loan_percent_income`, `term_months`); pay stub and bank statement files | Create or update the `applicants` row, create the `applications` row, store each file | `applicants`, `applications` (`status = submitted`), `documents` (path, name, MIME type, size, SHA-256, pages), files in `uploads/<id>/`, audit `intake` (with the form) and `completeness_check` | Missing or rejected document: `status = stopped_incomplete`, missing items in the audit row. Missing form field: refused, nothing saved |
| 2 Document Reader | `documents` rows and their files | Text layer or OCR → label parser; vision LLM fallback for failing fields (`EXTRACTION_MODE`) | Parsed values; audit `document_reader` rows ("read by text layer" or "read by OCR" with the fields found and failing, "vision fallback", "left for the officer") and one row per LLM call | Vision: fixable problem 1 retry; connection error 1 retry, then the fields stay `needs_review` |
| 3 Extraction validation | Parsed or vision values; page count | Check schema, types, pay period, dates, pages; compute annual income = gross pay × periods per year | `extracted_fields` (value, page, confidence, `method`, `extraction_model`, `needs_review`), an `annual_income` row computed by code, and the statement's `transactions` row; audit `extraction_validation` (with the method per field) | Any failed check or null required field: `needs_review = True`. On a re-run: annual income recomputed from the current fields as a new row |
| 4 Financial Calculator | Stored form values | `run_calculations`: loan-to-income, monthly payment, payment-to-income | `calculations` (metric, value, inputs, formula, assumptions); audit `calculations` | Income ≤ 0 or missing: ratios `None`; no term: 36 months assumed and recorded |
| 5a Rule and consistency checks | Form values, calculations, documented income (pay stub `annual_income`), extracted fields and statement transactions | `check_rules` against `RULES`; `consistency.check` | `flags` (`source = rule` or `consistency`, severity, evidence with value and limit); audit `rule_check` and `consistency_check` (what each check saw, or why it couldn't run) | None needed: deterministic code |
| 5b Pattern review | Current extracted fields of every document, plus form values (no images) | LLM looks for inconsistencies (JSON schema, thinking on) | Findings (not stored directly); audit LLM row | Reply not valid JSON: no findings, logged. Connection failure: `pattern review failed`, LLM error |
| 5c Evidence check | Findings; the same data | `check_finding`: cited document and field exist; no number absent from the data | `flags` (`source = pattern`, `severity = warning`, description and cited values); audit `evidence_check` (kept and discarded) | Invalid findings discarded and logged; the LLM cannot create critical flags |
| 6 Risk Scorer | Form values (the 8 model features) | `RiskScorer.score` with the EBM in `models/` | `risk_scores` (model version, probability, contribution per term); audit `risk_scoring` | Missing feature: error; the scorer refuses a model whose features differ from `train_ebm.FEATURES` |
| 7 Decision Coordinator | `application_id` only; five read-only tools over the stored results of the current run | LLM tool loop (thinking on), then a final answer in a schema whose reason codes are an enum | Answer (recommendation, reason codes, explanation, confidence); audit LLM rows, one row per tool call, `recommendation written` | Invalid tool call: error to the model, counts toward the limit. 8 calls: loop stops, `TOOL_CALL_LIMIT_REACHED`. LLM error: `coordinator failed` |
| 8 Output validation | Answer; this run's tool results; flags; probability | `validate_recommendation`: schema, reason codes, every number traced to a tool result, consistency | Audit `output_validation` (failures, attempts) | Schema or reason-code failure: 1 retry of the final answer. Still failing, or a number or consistency failure: `VALIDATION_FAILED`, recommendation kept |
| 9 Review Gatekeeper | Flags, validation result, `needs_review` markers, confidence, call limit, LLM errors | `gatekeeper` decides whether to mark the case | `recommendations` (recommendation, reason codes, explanation, confidence, `passed_validation`, `marked_for_additional_review`, `review_reasons`); `status = in_review`; audit `gatekeeper` and `status` | Every case goes to the officer; without a usable LLM answer the recommendation is `refer` |
| 10 Loan officer review | Everything above, the documents (hash-checked), the officer's name | Verify or correct fields; optionally Re-run checks; decide | `extracted_fields.verified_by_human`; `officer_reviews` (decision, reason codes, notes); `status = approved / denied / pending_applicant`; audit rows `human:<name>` | Name always required; deny needs a reason code; a decision is refused if the case is no longer in review |

## Design decision records

| Decision | Rationale | Alternative | Trade-off | Evidence |
|---|---|---|---|---|
| **Model variant c** (8 features, no interactions) instead of variant a | One readable term per feature, and no features that act as stand-ins for age | Variant a: EBM defaults, 10 features, 30 interaction terms | AUC 0.9204 vs 0.9413 (−0.021), Brier 0.1108 vs 0.0937, accuracy 84.3% vs 86.7%; lowest fairness ratio 0.928 vs 0.939 | Same split (17,713 / 4,429 loans, `random_state=42`). Judged by: the phase 2 rule (simplest variant within 0.01 AUC of the best, no ratio below 0.8 for groups of 100+) picked a; the team overrode it for interpretability and age-proxy removal, accepting the AUC cost |
| **Crop page images to their content** before the Document Reader | The server downscales large images, so small print on mostly blank pages became unreadable | Send full rendered pages | A little image processing per page; nothing measurable lost | Same 40 documents: field accuracy 145/200 (72.5%) on full pages vs 200/200 (100%) cropped; page accuracy 75% vs 100%. Judged by: field accuracy against the answer key |
| **`qwen3.5:35b`** as the active model instead of `qwen3.5:latest` | The smaller model is preferred only when it is not worse; on 20 samples it was worse on validation | `qwen3.5:latest` (smaller) | Larger model, but on this server it was also faster (38 s vs 113 s per application); it raised one false pattern warning in 15 clean samples | Same 20 samples, full workflow: extraction 200/200 both, planted mismatches 5/5 both, false mismatch flags 0/15 both, validation 20/20 vs 17/19. Judged by: the E10 rule (smaller model only if within 5 points on extraction and validation and catching at least as many mismatches); `latest` was 10.5 points lower on validation. This reversed an earlier one-sample choice |
| **Remove the previous-default rows and column** from training | All 22,858 applicants with a previous default are labelled repaid, an artifact of the synthetic data; kept, the model would learn that a previous default lowers risk | Train on all 45,000 rows with the column | Half the data is unused for training; prior defaulters are handled by a critical rule instead of the model | Default rate in those rows: 0.0%; cleaned rows: 22,142, default rate 45.2%. Judged by: the target check and the dataset analysis |
| **Numbers only from code, never from the LLM** | A lending explanation must not contain a number the system didn't compute or read | Trust the LLM's text | Some correct-but-rephrased answers fail and get marked; descriptions of numbers are not checked, only the numbers | Step 8 number check: unit tests reject 55% and 91% when no tool returned them and accept rounding (0.1975 as 19.75%); all 11 numbers in the S04 run's explanation were traced to tool results and it passed. Judged by: `validation.unsupported_numbers` |
| **Fixed workflow, model chooses tools only inside step 7** | Predictable order and a complete audit trail | An agent that decides which steps to run | Less flexibility; any new check is a code change | Every run's audit log lists the same steps in the same order; interrupted runs resume with no step repeated (Step 2 test) |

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
python train_ebm.py --check                  # confirm loan_status = 1 means default
python train_ebm.py --target-means default   # train the main model (variant c, under a minute)
python make_samples.py --only-new            # samples/ is committed; this rewrites only S21 onward
python eval/run_cases.py                     # evaluation cases on a database copy (eval/results/)
python eval/run_m3_cases.py                  # Milestone 3 cases (events, approvals, outbox, restarts)
streamlit run app/Home.py                    # the dashboard
python worker.py                             # the worker, in a second terminal
```

**Connecting the school server.** In `.env`, set `LLM_BASE_URL` to the server address (for
example `https://server:11434`), `LLM_API_KEY` to your key, and the model names
(`LLM_MODEL`, `LLM_MODEL_FINAL`, `LLM_MODEL_ACTIVE`). `LLM_NUM_CTX` (default 32768) and
`LLM_TIMEOUT_SECONDS` (default 120) apply to every call. The server must speak Ollama's API
(`/api/tags`, `/api/chat`) with `Authorization: Bearer <key>`. Without it, the dashboard still
works: LLM steps are skipped and applications are marked `LLM_UNAVAILABLE`.

`make_samples.py` wrote the 20 original fictional pay stubs and bank statements (5 with a planted
income mismatch) and `answer_key.json`; `--only-new` writes S21 onward and
`answer_key_new.json` without touching them. `eval/run_cases.py` needs them (see
[`eval/README.md`](eval/README.md)). `INTERRUPTED_AFTER_MINUTES` (default 15) sets when a stalled
run counts as interrupted.

`loans.db`, `receiver.db`, `.env`, `models/`, `models_experiments/`, `uploads/`, `inbox/`,
Phoenix data and any CSV are git-ignored; everyone who clones the project loads the data and
trains the model themselves. `samples/` (fictional documents marked SAMPLE) is committed.

## Limitations and responsible use

- **Synthetic data.** The dataset and sample documents are generated; accuracy figures describe
  this prototype, not real lending.
- **No true DTI.** There is no existing-debt column, so loan-to-income and payment-to-income stand
  in for debt-to-income; payment-to-income understates the real burden.
- **Assumed term.** With no term given, payments assume 36 months, and the assumption is stored
  with each result.
- **Demographics are never used for decisions.** Gender and age are excluded from the model and
  appear only in the fairness report and the Borrower insights tab. Employment experience and
  credit history length, which track age closely, were removed from the model as well. Other
  features can still carry some age signal; the fairness report checks the outcome by age band.
- **LLM limits.** The LLM can misread documents (real scans will do worse than the clean
  samples), miss inconsistencies, or describe correct numbers inaccurately. That is why code
  validates every extraction and number, the gatekeeper marks uncertain cases, the officer can
  verify fields against the documents, and the officer decides.
- **The LLM never produces a number and never decides.** Numbers come from extraction, the
  calculator, the rules or the model; recommendations are suggestions.
- Applicant documents are sent only to the configured school server.

## Next steps

**Most important remaining limitation:** everything is measured on synthetic data and clean,
generated documents. The 100% extraction accuracy and the model's AUC say nothing yet about real
applicants or real scanned paperwork.

Next implementation priorities, in order:
1. Add harder test documents: scans, rotation, blur, other layouts, and borderline income gaps
   (10 to 20%), and rerun the model comparison on them; the current samples are too easy to
   separate the models on extraction.
2. Reduce pattern-review latency and timeouts (it was the slowest step and timed out once with
   `qwen3.5:latest`), for example by trimming its input or raising `LLM_TIMEOUT_SECONDS` for that
   call only.
3. Replace the substitute ratios with true debt-to-income once existing-debt data is available
   (for example from a credit bureau connection).
4. Validate the model on real (non-synthetic) loan outcomes before any real-world use.

## AI-use disclosure (draft)

*Draft for the team to complete and correct.*

- **Specifications:** the build specifications (`CLAUDE.md`, `CLAUDE2.md`, `CLAUDE3.md`) were
  written by the team and developed with Claude.
- **Code and tests:** Claude Code wrote the code, the tests and this documentation from those
  specifications, step by step.
- **The LLM inside the system:** `qwen3.5` models on the school server read documents, review
  patterns, write recommendations and answer chat questions, all bounded and checked by code.
- **How outputs were verified:** every build step has a test that was run and checked;
  `eval/run_cases.py` reruns the evaluation cases on a database copy; the Document Reader was scored against an answer key; charts and diagrams were rendered
  and checked by eye; the team reviewed the results. *(Team: add your own manual checks.)*

## Decisions to revisit from Milestone 1

*To be completed by the team.*

## Project status

**Done.** Phase 1: data, database, calculations, EBM, dashboard. Phase 2: review fixes, model
experiment, model graphs, returning applicants, the LLM layer, dashboard additions. Phase 2b
(Milestone 2 fixes): model variant c, interrupted-run recovery, invalid-output retries, reason
codes as an enum, Re-run checks after a correction, the evaluation script, diagrams and report
material.

All server-dependent checks were completed after reconnecting: the 20-sample model comparison
(which set `LLM_MODEL_ACTIVE=qwen3.5:35b`), the two LLM evaluation cases, and the confirmation
that the server enforces the reason-code enum.

**Planned:** see Next steps.

The build followed three specification files, `CLAUDE.md`, `CLAUDE2.md` and `CLAUDE3.md`, which
are kept out of the repository.

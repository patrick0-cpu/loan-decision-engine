Phases 1 and 2: see `docs/archive/BUILD_LOG_phase1-2.md`.

# Build log: Phase 3 (Milestone 3)

Started 2026-11-03. Before any change the real `loans.db` had 45,000 `historical_loans` rows, 0 rows in every application table, and 1 `audit_log` row (a live chat question from an earlier session, `application_id` empty). `receiver.db` and `inbox/` did not exist; `uploads/` was empty. Tests write only to database copies.

Setup before Part A:
- The school server's certificate doesn't verify (`SSLCertVerificationError`). As you asked,
  certificate checking is skipped **for that server only**: `llm.py` sends every school-server
  request through one `requests.Session` with `verify=False` and silences urllib3's
  `InsecureRequestWarning` only when the warning names that host. Checked: the server answers
  (`qwen3.5:35b`, `qwen3.5:latest` listed) and a request to another host with a bad certificate
  still fails verification.
- `.env`: the Phase 3 settings were added with the values from CLAUDE.md, and `KEV_BASE_URL` was
  changed from `https://localhost:8000` to the specified `http://localhost:8000` (Kev answers
  only on http). `.env.example` lists every setting.
- `.gitignore`: you had replaced the `CLAUDE*.md` lines with `docs/`. That would also ignore
  `docs/production.md` and the timeline images this phase writes there, so the line is now
  `docs/archive/` (the archived specs and log stay out of the repository). Added `inbox/` and
  `phoenix_data/`. `receiver.db` is covered by `*.db`.
- README: the three build-log mentions were removed (file tree, AI-use disclosure, project
  status), with none added.
- Kev probe: `http://localhost:8000` is a llama.cpp server (`Server: llama.cpp`, model
  `ggml-org/Kev-4B-GGUF:Q8_0`); `/health` ok; there is no `/openapi.json` or `/docs` (404). The
  model card says Kev is "a decision model, to be used via `/v1/systemone`", linking llama.cpp
  PR #29818, which documents the request shape (`state` plus a `questions` map; each question
  has `type` `choice`, `noul` or `score`, `instructions`, optional `criteria`). One request in
  that shape with neutral test text (no applicant data) showed the response: `choice` returns
  `choice`, `probabilities` per option and `confidence`; `noul` returns a 0-to-1 `noul` score;
  `score` returns an ordinal score with a legend; `usage.input_tokens`. So the format comes from
  the running service and its documentation, and the Kev stop condition does not apply.

### Part A. Foundations

### A1. Run ID and token logging — ✅ Done
- Test (database copy, S04, full workflow with the LLM): all 54 rows the run created
  (2 documents, 11 extracted fields, 3 calculations, 4 flags, 1 risk score, 1 recommendation,
  31 audit rows) carry the same `run_id`, equal to `applications.current_run_id`. All 6 LLM calls
  have input and output tokens and an image count (document reader 1,410/161 tokens with 1 image
  and 2,774/221 with 2; pattern review 1,620/98; Coordinator 975/311, 2,689/185 and final
  2,656/212).
- Changes: `db.py` (a `run_id` column on documents, extracted fields, calculations, flags,
  risk scores, recommendations, officer reviews, audit log and every new table; `run_context()`
  and `current_run_id()`; a `before_insert` listener stamps the active run id on every new row;
  `applications.current_run_id`). `workflow.py` (new, resume and re-run each run in their own
  run id; start and continue of a new application share one). `llm.py` (`input_tokens` from
  Ollama's `prompt_eval_count`, `output_tokens` from `eval_count`, in every LLM audit row).
- README sections changed: none in this step.
- Decisions: the run id is held in a context variable and stamped by one listener, so no call
  site can forget it. Existing run boundaries are kept: an evaluation is still the initial run
  or a re-run ("current" rows), and a Resume is a new run id within the same evaluation. Each
  finished step now also writes a `timeline` audit row (start, end, duration) for F3.
- Problems: my first test query was ambiguous (`run_id` in a join); fixed in the test.

### A2. State machine — ✅ Done
- Test: on a database copy, each of the 38 allowed transitions was applied to a fresh
  application in its starting state and gave the expected next state. Three disallowed
  transitions (`completed` + `officer_approve`, `submitted` + `all_confirmed`, `denied` +
  `actions_queued`) were rejected: the state stayed the same and a `transition rejected` audit
  row was written for each. All dashboard pages render.
- Changes: new `state_machine.py` (`TRANSITIONS`, `transition()`, `can()`). `db.py` (13 states;
  migration of the `applications.status` constraint). `workflow.py` (every status change goes
  through `transition()`: `incomplete`, `start_processing`, `workflow_complete`,
  `mark_stopped`, `rerun_checks`; interrupted runs are those stuck in `submitted` or
  `processing`).
- README sections changed: new "Application states" section (state diagram and the full
  transition table, generated from `TRANSITIONS`). All README diagrams parse.
- Decisions: the constraint migration follows rule 24. In the real `loans.db`, `applications`
  is empty but `audit_log`, which references it, holds one row, so `applications` may **not** be
  recreated. The new constraint only adds values, so the migration widens it in place with
  SQLite's documented `writable_schema` procedure: a backup of the file is taken first
  (`loans.pre-migration-<time>.db`), no row is read or changed, `schema_version` is
  incremented, and `PRAGMA integrity_check` must return ok. A constraint that would drop values
  from a table holding data is refused. `flags` (empty and unreferenced) is recreated normally
  to add the `consistency` source. Tested on a copy of the real file: integrity ok, the one
  audit row intact, new states accepted, unknown states rejected, and a second start changes
  nothing. An expired approval sends the case to `expired`, which the review queue treats like
  `in_review` (it is decided again).
- Problems: the first migration draft ran `VACUUM INTO` inside SQLAlchemy's automatic
  transaction, which SQLite refuses; it now uses the raw connection.

### Part B. Simulated external receiver — ✅ Done
- Test (fresh `receiver.db` in a scratch folder): the same key `app1-book-v1` sent twice gave
  one booking (the same reference `LN-77DBC2420D` both times, the second marked `duplicate`, 1
  repeat counted). Two injected failures made the first two notice attempts raise
  `ReceiverError` and the third succeed, so there was 1 notice. With a lost confirmation and a
  0.5 s delay, `book_loan` raised `ReceiverTimeout` after 0.5 s, and `lookup` then found the
  processed request (`LN-ECDFFE7370`), while an unknown key returned None. Final counts: 2 loans,
  1 notice. The real `receiver.db` was not created. The Operations page renders the receiver view
  (2 / 1 / 1).
- Changes: new `receiver/` (`client.py`: `send_notice`, `book_loan`, `lookup`, `set_faults`,
  `reset_faults`, `effects`; tables `processed_requests` and `faults`). New
  `app/pages/6_Operations.py` (receiver view; the rest arrives in F2).
- README sections changed: Architecture (file tree; a "Simulated receiver" paragraph).
- Decisions: fault settings live in `receiver.db`, so a test process and the worker share them.
  A lost confirmation commits the effect before raising the timeout, which is exactly the
  "processed but unconfirmed" case. A repeated key increments a `repeats` counter so duplicates
  can be counted without a second effect. The location comes from `RECEIVER_DATABASE_URL`
  (default `sqlite:///receiver.db`), resolved against the project root like `loans.db`.
- Problems: none.

### Part C. Events and the worker

### C1. Events table — ✅ Done
- Test: covered by C3. An inbox event was recorded with `status = done`; the same `event_id`
  again set `duplicates = 1` and `last_duplicate_at`, wrote a "duplicate event ignored" audit
  row, and had no other effect.
- Changes: `db.py` (`events` with every column in the spec plus `application_id`, `claimed_at`,
  `duplicates`, `last_duplicate_at`). New `events.py` (`record`, `claim_next`, `reclaim_stuck`,
  `finish`).
- README sections changed: new "Events and the worker".
- Decisions: duplicates are detected by the unique constraint on `event_id` (the insert fails,
  then the original row's counter is updated), so two workers recording the same file at once
  can't both succeed.
- Problems: none.

### C2. Event sources — ✅ Done
- Test: covered by C3 (inbox) and D/E (dashboard decisions, timers, receiver confirmations).
- Changes: `worker.py` (`ingest_inbox`, `fire_timers`), page 3 (stores the uploads under
  `inbox/staged/<event_id>/` and records `application_submitted`; it shows the progress the
  worker makes), page 4 (decisions, notice approvals, re-run, resume and stop as events).
- README sections changed: "Events and the worker" (sources table), Features.
- Decisions: the inbox location comes from `INBOX_DIR` (default `inbox/`), so tests use a
  scratch folder and the real `inbox/` stays empty. An inbox file whose original was already
  moved (a duplicate) goes to `inbox/processed/duplicates/`. Timer event ids are deterministic
  (`deadline-<case>-<since>`, `expire-<approval>`), so each fires once.
- Problems: none.

### C3. Worker — ✅ Done
- Test (database copy, scratch inbox and receiver, full workflow with the LLM):
  1. S06 dropped into the inbox → `python worker.py --once` created application #1
     (`in_review`), the event ended `done`, and the files moved to `inbox/processed/inbox-S06-001/`.
  2. The same file dropped again → 1 duplicate recorded, still 1 application.
  3. S09 dropped, worker started, and **killed during pattern review** (event `processing`,
     application #2 `processing` at `pattern_review`). Restarted with
     `EVENT_CLAIM_TIMEOUT_SECONDS=1`: the stuck event was reclaimed (1 audit row), the worker
     found application #2 through `source_event_id` and continued it, it ended `in_review`, the
     event ended `done` after 2 attempts, still 1 application for the event, and no step
     completed twice.
- Changes: new `worker.py` (loop and `--once`; handlers for every event type; each event is
  processed in its own run, so its rows share a `run_id`), new `settings.py` (settings with the
  design defaults; `*_HOURS` overridable by `*_MINUTES` or `*_SECONDS`).
  `workflow.start_application(source_event_id=…)`.
- README sections changed: "Events and the worker", Setup (start the worker).
- Decisions: the workflow runs inside the worker. A workflow exception moves the case to
  `failed` (the event ends `failed`), while a killed worker leaves it `processing`, to be
  reclaimed and continued. Outbox sends run in the run that approved them, so the timeline
  groups an approval with its sends.
- Problems: none.

### Part D. Human oversight

### D1. Oversight table — ✅ Done
- Test: checked against the build. Every approach named exists: approval before execution
  (approvals table, page 4), monitoring with intervention (Operations page controls, finished in
  F2), later audit (audit log, run timeline), no human review (chat, read-only).
- Changes: README only.
- README sections changed: new "Human oversight" (oversight table).
- Decisions: the recommendation is listed as "approval before execution" because nothing it
  says is acted on without an officer's recorded decision.
- Problems: none.

### D2. Roles and escalation — ✅ Done
- Test (database copy, events applied by the worker): S04 (recommended deny), approved by a loan
  officer → `escalated` ("differs from the official recommendation"). A second loan-officer
  decision on the escalated case was **rejected** ("needs a senior officer"); the senior
  officer's approval completed it (1 loan, 1 notice). S06 resubmitted for $30,000 (above the
  25,000 limit): the loan officer's approval → `awaiting_second_approval` with nothing booked; a
  senior approval carrying a stale content hash was **rejected**; the senior's real approval
  completed it, with approvals from both roles on record. Review deadline escalation is tested
  in F1 (timeout case).
- Changes: `oversight.py` (`apply_decision`, `needs_second_approval`, `disagrees`),
  `state_machine.py` (senior transitions, including approve or deny directly from `in_review`),
  page 4 (name and role, senior queue view).
- README sections changed: "Human oversight" (roles and escalation; authentication planned, not
  built).
- Decisions: `refer` never counts as a disagreement, since it leaves the decision to the officer.
  A senior officer's approval counts as both approvals, so a senior can approve a large loan
  alone, and escalated cases are decided by a senior. Disagreements are recorded in
  `officer_reviews` with the role, then escalated without creating approvals.
- Problems: none.

### D3. What the reviewer sees — ✅ Done
- Test: page 4 renders for the cases in the C database, showing the proposed action ("Book loan
  of $13,000 in core banking and send the approval notice to …"), the full notice text, the rule
  for each flag, conflicts (inconsistent documents for S09), approvals and outbox tables.
- Changes: `app/shared.py` (`show_oversight`, `applicable_rule`), `oversight.py` (`proposal`,
  notice templates, `conflicts`).
- README sections changed: "Human oversight" (what the reviewer sees).
- Decisions: notices come from fixed templates filled by code (amount, rate, term and monthly
  payment from the calculations; reasons from a fixed text per code), so no LLM writes a number
  into a letter. Every notice is marked SAMPLE.
- Problems: none.

### D4. Approvals — ✅ Done
- Test (database copy, decisions made on page 4 with AppTest, worker run after each):
  approval of S06 → 2 approval rows (same content hash `622e218428…`, 72 h expiry) and 2 outbox
  actions written in one transaction → booked and notified → `completed`. Denial of S09 → no
  booking; after the separate notice approval, 1 adverse action notice and `completed`. A stale
  content hash was rejected (D2). Expiry and the timeout path are tested in F1.
- Changes: `db.py` (`approvals`), `oversight.py` (`_approve`, `_queue`, `apply_notice_approval`,
  `approval_problems`), `worker.py` (`approval_expired` and `review_deadline` handlers).
- README sections changed: "Human oversight" (approvals; the S06 worked example with what the
  approval authorized).
- Decisions: the content hash covers every proposed action's payload, the notice text and the
  snapshot hash, so one hash binds the whole decision; each action still gets its own approval
  row. The idempotency key is derived from the case, the action and the content hash, so a
  repeated approval event can't queue anything twice. Approval expiry fires a timer event that
  cancels the case's unsent actions and moves the case to `expired`, which returns it to the
  queue.
- Problems: none.

### Part E. Outbox and execution — ✅ Done
- Test (database copy, fresh receiver):
  - S06 approved with a **lost confirmation** injected for the booking: sending → unconfirmed →
    (next cycle) lookup found it → confirmed after 1 attempt and 1 lookup; receiver exactly 1
    loan and 1 notice; case `completed`.
  - S10 approved with the receiver failing every request: each action failed 3 times with
    increasing delay (0 s in the test) → `failed` → case `failed`, shown first in the queue
    ("Act now: a failed external action", senior officer). Retried from page 4 (same keys): the
    case stayed `failed` until the last failed action was retried, then both confirmed and the
    case `completed`, with exactly 1 loan for the case.
- Changes: `db.py` (`outbox`), new `outbox.py` (`process_action`, `send_due`), `worker.py`
  (`send_outbox`, cancel and retry handlers, pause and resume).
- README sections changed: new "External actions and safe retries" (duplicate, late and
  unexpected events, safe retries, lost confirmation).
- Decisions: an action is committed as `sending` before the receiver is called. An action found
  in `sending` (worker killed mid-send) is treated like `unconfirmed`: lookup first. The retry
  delay starts at `RECEIVER_RETRY_DELAY_SECONDS` (default 2) and doubles. Added a `cancelled`
  status for actions cancelled by an officer or by an expired or invalid approval, so they are
  never counted as failed.
- Problems: Retry first moved the case back to `actions_pending` when one of two failed actions
  was retried, hiding the other; now the case stays `failed` until no failed action is left.
  A failed action on a case already `failed` no longer logs a redundant rejected transition.

Note on commits: Parts C, D and E share files (the worker, page 4, `oversight.py` and
`outbox.py`), so they were committed together.

### F1. Milestone 3 test cases — ✅ Done
- Test: `python eval/run_m3_cases.py` (each case on its own copy of `loans.db` and a fresh
  `receiver.db`, real worker processes): **8 of 8 pass** (Approved run, Rejection, Timeout,
  Duplicate event, Lost confirmation, Interrupted and resumed, Pending review survives a restart,
  Second approval). Results in `eval/results/2026-11-04/m3_cases.md` and `.json`, with states,
  events, approvals, outbox rows and receiver counts per case.
- Changes: new `eval/run_m3_cases.py`; `worker.py` (`open_engine`: retries the first connection).
- README sections changed: "Evaluation" (new "Milestone 3 test cases"), "Setup".
- Decisions: decisions are recorded as events exactly as page 4 records them (with the content
  hash shown), so the worker path is the one tested. The restart case starts a real Streamlit
  server and opens it in headless Chrome, and only passes if the dashboard's "dashboard started"
  row appears before and after the restart. The timeout case shortens the durations with the
  `..._SECONDS` overrides and pauses sending, so the approval expires unexecuted.
- Problems:
  - The first full run had 5 of 8 passing. Two cases failed because their worker processes
    started while `document_reader.py` was being edited for Part G (a syntax error for a few
    minutes). Lesson: no edits to modules the worker imports while worker tests run.
  - "Lost confirmation" failed with `sqlite3.OperationalError: disk I/O error`, reproducibly:
    for about a second after Windows kills a process, opening its SQLite files fails. The test
    now waits until both databases open again after a kill, and the worker retries its first
    connection (`open_engine`, 10 tries, 1 s apart), so a restart right after a crash also
    works.
  - A worker from a case that raised before its kill kept running. Every process a case starts
    is now stopped at the end of the case, even on failure.
  - In the recorded full run, the restart case counted 21 "worker started" rows where 2 were
    expected. Single reruns after the orphaned processes were stopped show the right counts (4
    restart markers in the restart case, 3 in the lost confirmation case). The cause wasn't
    fully established; the full run is repeated after Part H.

### F2. Operations page — ✅ Done
- Test (database copy): five applications with waiting times of 50, 45, 37, 1 and 2 hours, an
  approval expiring in 2 hours and a failed action. Review recommendation: Overdue 1 (red),
  Due soon 1 (amber). Oldest waiting is red at 50 h and amber at 37 h (0.75 × 48 = 36), neutral
  at 35 h. Open and Done today stay neutral. The Overdue cell lists only the overdue case, the
  Due soon cell only the due-soon case. The expiring approval, the overdue case and the failed
  action are tier 1, above the rest ("ordered by rules"). The page renders (AppTest) with the
  "overdue" and "!" markers, and Needs attention is hidden while no Kev score exists.
- Changes: new `monitor.py`; `app/pages/6_Operations.py` rewritten (monitor fragment, drill-down,
  interventions, timeline, receiver view); `queue_priority.py` (cases with an approval about to
  expire are in the queue, tier 1).
- README sections changed: new "Operations page"; "Features".
- Decisions: "Done today" counts officer reviews, notice approvals, field confirmations, used
  approvals and retries since midnight UTC. "Failed" on the failed-action row counts the open
  failed actions. An approved case that is executing appears in the queue only while one of its
  approvals is about to expire (then it needs a person: for example, sending is paused).
- Problems: the queue first left out the case with the expiring approval (its status
  `actions_pending` wasn't a waiting state); fixed as above.

### F3. Run timeline — ✅ Done
- Test: the timelines of "Lost confirmation" and "Pending review survives a restart" (database
  copies from F1) show the full sequence. Lost confirmation: steps, LLM calls, the decision and
  approvals, `sending`, `unconfirmed` (red), the worker restart, the lookup, `confirmed (lookup)`
  and `actions_pending -> completed`. Pending review: the dashboard and worker restarts, then the
  approval and its execution. Exported to `docs/timeline_lost_confirmation.png`,
  `docs/timeline_pending_review_restart.png` and a zoomed `_actions.png` of each.
- Changes: new `timeline.py`, `timeline_chart.py`; `workflow.py` (a `step finished` audit row
  per step with start, end and duration); `worker.py` and `app/shared.py` ("worker started",
  "dashboard started" rows).
- README sections changed: "Operations page" (run timeline and the two exported images).
- Decisions: no new table. Step start and end go in the existing audit log, and LLM and Kev
  call start times are derived from the row time minus the recorded duration. "All runs"
  shows every run of a case with the restarts between them, including starts up to 5 minutes
  before the first run. The zoomed image starts at the restart just before the review.
- Problems: the first export squeezed the review and execution phase into a few pixels at the
  end of a long run; added the zoomed image.

### G1. Extraction chain — ✅ Done
- Test:
  - Parser alone against the answer keys: S01 to S20 (40 PDFs) read by the text layer **and**
    by OCR of the rendered pages, 0 mismatches each way. S21 to S25 (new layouts and the two
    photos), 0 mismatches.
  - Workflow on a database copy (`test_g.py`): S06 and S21 read fully by `text`; S24's photo
    pay stub by `ocr` and its PDF statement by `text`; S25's photo statement by `ocr`. Every
    field equals the answer key.
  - A blank image as the pay stub: with `no_llm`, every field `needs_review`, "left for the
    officer", no vision call, `EXTRACTION_NEEDS_REVIEW`. With `hybrid`, 1 vision call, the stub's
    fields get `method = vision`, and the readable statement stays `text`.
- Changes: new `extraction.py` (text layer, OCR, label parser, transactions, the chain);
  `document_reader.py` split into `vision_read` and `save_fields` (`read_document`, the vision
  reader for every field, kept for Part K); `workflow.py` (step 2 uses the chain and runs even
  when the LLM is down); `requirements.txt` (pdfplumber, rapidocr, onnxruntime, kaleido).
- README sections changed: intro, "Features", the workflow diagram (step 2, the fallback
  branch), "Branch conditions", "Steps", "Step contracts".
- Decisions:
  - RapidOCR's current package is `rapidocr` (3.10.0) with `onnxruntime`; its models ship
    inside the package, so nothing is downloaded at run time (rule 15).
  - A PDF page with fewer than 40 characters of text counts as a scan.
  - The text layer keeps only horizontal, dark characters (pdfplumber reported the rotated
    light-grey watermark as upright). OCR drops steeply rotated boxes and straightens a slight
    tilt by the boxes' median angle before grouping them into lines.
  - The vision fallback reads the document but only the failing fields take its values.
  - Bank statement transaction lines are stored as a `transactions` field (not reviewed) for
    the consistency checks.
- Problems: the S25 photo's amounts landed on separate lines from their dates (1.5° tilt); fixed
  with the tilt correction. New wordings ("Every week", "Once a month") were added to the pay
  frequency parser. A patch briefly wrote real newlines into an f-string in
  `document_reader.py` (fixed; see F1 for its side effect).

### G2. Consistency checks — ✅ Done
- Test (database copy): S23 gets `EMPLOYER_NAME_INCONSISTENT` (warning, `consistency`). S21
  (new layout, deposits fit) gets no consistency flag. S01 keeps `INCOME_MISMATCH` (critical,
  rule) and gets `PAY_FREQUENCY_INCONSISTENT`: weekly pay but 2 deposits in 30 days.
- Changes: new `consistency.py`; `workflow.py` (a `consistency_check` step after the rules);
  reason texts in `oversight.py`, `app/shared.py` (applicable rule) and `assistant.py`.
- README sections changed: "Features", "Branch conditions", "Steps", "Step contracts".
- Decisions:
  - Stated vs documented income stays the existing `INCOME_MISMATCH` rule, not repeated.
  - Deposits are net pay, so the deposits check allows 55% to 125% of stated monthly gross.
  - The pay frequency check allows floor to ceiling of the expected count over the statement
    days.
  - The employer check runs only when a deposit names an employer.
  - All three are `warning` flags. Their tolerances are constants in `consistency.py`, not
    `RULES`, which is unchanged.
- Problems: none. Note for the team: the original samples always have 2 payroll deposits, so
  weekly and monthly samples now get `PAY_FREQUENCY_INCONSISTENT`. That is a real inconsistency
  in how those documents were generated, not a false positive of the check.

### G3. Input snapshot and case summary — ✅ Done
- Test: every G test run stored one snapshot (64-character hash) after the risk score;
  `case_summary` rendered the loan request, incomes and documents (with the deposit lines), the
  calculations with their limits, the rule and consistency flags with values and limits, and
  the risk score with its drivers, with no name, gender or age (checked in the test). The
  summary of S21 is in the test output.
- Changes: `snapshot.py` (`case_summary`).
- README sections changed: "Features". The decision modes that read it are documented in Part H.
- Decisions: the snapshot was added in Part D (approvals bind to its hash); Re-run checks
  starts a new run, so it builds a new snapshot, and Resume keeps the run's snapshot because its
  inputs don't change. The summary prints only fields the snapshot holds (the stored form keeps
  the model's columns, not years of employment or credit history length).
- Problems: the first summary printed "Years of employment: None"; fixed as above.

### G4. Test samples for extraction — ✅ Done
- Test: SHA-256 of all 41 files in `samples/` recorded before any change
  (`samples/originals.sha256`). A full run of the changed `make_samples.py` into a scratch
  folder reproduced all 41 byte for byte (`sha256sum -c`: 41 OK). `--only-new` then wrote S21 to
  S25 into `samples/` (identical to the full run's), and the originals still match (41 OK);
  `answer_key.json` is unchanged.
- Changes: `make_samples.py` (`originals`, `new_samples`, `--new-seed`, `--only-new`, a
  read-only database connection); `samples/` (11 new files, `answer_key_new.json`,
  `originals.sha256`); `.gitignore` (`samples/` is no longer ignored); new `.gitattributes`
  (`samples/** -text`, so git stores and checks out the files byte for byte and the recorded
  hashes hold on every platform).
- README sections changed: "Test data", "Setup".
- Decisions:
  - The new answers are a separate file, `answer_key_new.json`. Adding a section inside
    `answer_key.json` would have changed its hash.
  - New rows are drawn from rows the originals didn't use.
  - S21 to S23 use the new layout. S24 is the original layout with a photo pay stub (JPEG).
    S25 is an original pay stub with a photo of the new one-page statement (PNG). S23 carries
    a planted employer mismatch.
  - `make_samples.py` now opens `loans.db` read-only. It only reads `historical_loans`, and it
    shouldn't trigger the schema migration.
- Problems: none.

### H1. Mode A: Qwen with the case summary — ✅ Done
- Test (database copy, `test_h.py`): S06 with Mode A gave one official `qwen` record, `refer`,
  validation passed. Its explanation cites the 2.4% probability and the pay frequency
  inconsistency, and every number was traced to the snapshot. As a shadow on S04 it gave `deny`,
  validation passed.
- Changes: new `decision.py` (`run_qwen`, `schema_a`, `field_paths`, `allowed_codes`);
  `workflow.py` (steps 7 and 8 rebuilt around the decision modes; pattern review removed);
  `pattern_review.py` deleted.
- README sections changed: "Workflow" (new diagram, control paragraph, branch table, steps),
  "Step contracts", new "Decision modes, Kev and the assistant's tools".
- Decisions:
  - One call with thinking on, plus at most one retry on a schema or reason-code failure, the
    same bound as before.
  - Findings may cite only snapshot field paths (an enum in the schema, checked again in code),
    and their numbers are checked like the explanation's.
  - Pattern review is gone from the workflow: the code consistency checks (G2) and Mode A's
    findings replace it.
- Problems: none.

### H2. Variant A-tools (evaluation only) — ✅ Done
- Test: imports and runs in Part K (the tool loop is unchanged; its tools now return snapshot
  data).
- Changes: `coordinator.py`. `get_pattern_findings` is replaced by `get_consistency_checks`,
  and the five tools (`snap_*`) read only the input snapshot. An AGENT span wraps the loop.
- README sections changed: "Decision modes, Kev and the assistant's tools".
- Decisions: the assistant keeps the database-reading `get_application` and `score_risk`, which
  answer about any application.
- Problems: none.

### H3. Mode B: Kev 4B — ✅ Done
- Test:
  - Probe: `/health` returns `{"status":"ok"}`; `/v1/models` lists `ggml-org/Kev-4B-GGUF:Q8_0`
    (output modality "decisions"); `/openapi.json` and `/docs` return 404. The format of
    `POST /v1/systemone` came from the running service: a first request with `criteria` as a
    list got HTTP 400 "criteria must be a non-empty object", and the object form answered in
    0.65 s with probabilities, scores and `usage.input_tokens`.
  - `test_h.py` on a database copy: S06 → `approve` (approve 0.82, deny 0.03, refer 0.15),
    validation passed, 8 decision keywords. S04 (planted mismatch) → `deny` with reasons
    INCOME_MISMATCH 0.93, LOAN_TO_INCOME_HIGH 0.87, PAYMENT_TO_INCOME_HIGH 0.79,
    MODEL_DRIVER:loan_percent_income 0.79, `consistent_income` 0.16, marked
    `CRITICAL_FLAG:INCOME_MISMATCH`.
  - Every record carries the snapshot hash. `kev_scores_wide` has one row per application and
    one column per keyword (decision and priority).
  - Kev stopped (port 8999): `refer`, `KEV_UNAVAILABLE`, mode kev, and no Qwen decision call.
  - Page 4 shows the scores from the view, colored, and "ordered by Kev".
- Changes: new `kev.py` (`ask`, `stored`, `refresh_wide_view`, `wide_scores`); `decision.py`
  (`run_kev`, `kev_questions`, `explain_kev`); `workflow.py` (`decision_mode`,
  `_recommendation_row`); `app/shared.py` (`show_kev_scores`, mode shown with the
  recommendation).
- README sections changed: "Features", "Workflow", "Decision modes, Kev and the assistant's
  tools".
- Decisions:
  - Q1 to Q3 go in one request.
  - A choice question gives one row per option (`rec_approve`, `rec_deny`, `rec_refer`).
  - Q2 asks about the snapshot's flag codes and top risk drivers. The reason codes are the top 4
    scoring at least 0.5.
  - The confidence is the chosen option's probability, so the gatekeeper's 0.7 rule applies to
    Kev too.
  - Kev's scores are accepted as number sources in step 8.
  - The view is rebuilt from the distinct keywords whenever a new keyword is stored. It's a
    view, not a table, so rule 24 isn't involved.
- Problems: the first view used `snapshots.id`, but the table's key is `snapshot_id`; it now
  picks the latest snapshot by `rowid`.

### H4. Shared output and shadow mode — ✅ Done
- Test: S04 with `SHADOW_MODE=true` gave two records (kev official, qwen unofficial) with the
  same snapshot hash; both said `deny`, so there was no escalation. The disagreement path
  (`MODES_DISAGREE`, `workflow_escalated` → `escalated`) is code-checked but no test sample
  disagreed. The Operations page shows the shadow evaluation view.
- Changes: `workflow.py` (shadow run, `_recommendation_row` for both, escalation);
  `app/pages/6_Operations.py` (shadow view).
- README sections changed: "Workflow", "Decision modes, Kev and the assistant's tools".
- Decisions: the shadow record never counts as the current recommendation (`official = false`
  is excluded) and appears only on the evaluation view.
- Problems: none.

### H5. Queue priority with Kev — ✅ Done
- Test (database copy, same `test_h.py`):
  - S04 (priority 0.84) ranks above S06 (0.41) in the same tier, once every case has scores
    ("ordered by Kev").
  - An expiring approval on the lowest-scored case (0.36) ranks first (tier 1) whatever the
    scores.
  - With a case that has no score (Kev was stopped for it), the queue says "ordered by rules".
  - A queue refresh made no Kev call (audit count unchanged).
  - `conflict` was reused from Mode B's consistency scores and logged ("conflict reused from
    Mode B").
  - The Needs attention column appears on the monitor once scores exist.
- Changes: `queue_priority.py` (`score_case`); `workflow.py` (scores a case right after the
  gatekeeper, once per snapshot); `monitor.py` (`waiting_by_group`); `app/pages/2_Model.py`
  (new "Fairness of waiting" section, which renders on the database copy).
- README sections changed: "Decision modes, Kev and the assistant's tools" (queue priority).
- Decisions:
  - The priority score is the higher of `conflict` and `delay_risk`, plus aging (+1 per full
    review deadline waited).
  - If any waiting case lacks a score, the whole queue uses the rule order, so cases with and
    without scores are never mixed.
- Problems: none. Note: the fairness of waiting can show only "not recorded" groups today. The
  intake form doesn't collect gender or age, so applicants created through the workflow have
  none. The aggregate shows a median only for groups of at least 100 cases.

### K4. Speed test, Kev vs Qwen — ✅ Done
- Test: `python eval/speed_test.py`, the same 20 snapshots (S01 to S20), only the decision step
  timed, one untimed warm-up per model. **Mode B (Kev) median 2.89 s, slowest 3.32 s, 20 calls.
  Mode A (Qwen `qwen3.5:35b`) median 43.43 s, slowest 76.46 s, 20 calls. Kev is 15.0 times
  faster.** H5 priority scoring: median 2.46 s, slowest 2.52 s per case. The recommendations
  agree on 14 of 20 (`eval/results/2026-11-04/speed_test.md`).
- Changes: new `eval/speed_test.py`. Applied the team's decision: `workflow.decision_mode`
  accepts only `kev` (another value is ignored with a warning), `.env.example`, README, and
  workflow docstrings.
- README sections changed: "Features", "Workflow", "Decision modes, Kev and the assistant's
  tools".
- Decisions:
  - Per the team's rule, Kev being faster makes it the only official mode. There is no Qwen
    backup when Kev is down (`KEV_UNAVAILABLE`, refer).
  - Qwen keeps the chat assistant and the vision fallback. Mode A and A-tools stay in the code
    for evaluation and `SHADOW_MODE` only.
  - The dashboard had no mode selector to remove.
- Problems: none.

### I. `query_data` for the chat assistant — ✅ Done
- Test: `python eval/run_query_eval.py`, 20 questions with known answers in
  `eval/query_questions.json`, on a database copy with 4 sample applications (`qwen3.5:35b`).
  - **Run 1: 18/20** (`eval/results/2026-11-04/query_eval_run1.md`). Q08 filtered
    `previous_default_on_file eq true` instead of "Yes", and Q20 filtered `loan_intent eq
    venture` instead of "VENTURE". Both returned no rows.
  - After the exact category values were added to the tool description, plus a "No rows
    matched…" hint with the allowed values: **run 2: 19/20**
    (`eval/results/2026-11-04/query_eval.md`). Q18 failed because the model gave up after a
    tool error and said so.
  - Also checked by hand: a filter on gender is refused ("gender and age can only be group_by
    columns"); gender groups carry the aggregate note.
- Changes: new `query.py` (spec schema, `check`, `build`, `run`, read-only engine with a time
  limit); `assistant.py` (`portfolio_stats` replaced by `query_data`; `Answer.queries`);
  `app/shared.py` (`show_query`: the reading, the table and the chart in the chat panel); new
  `eval/query_questions.json`, `eval/run_query_eval.py`.
- README sections changed: "Features", "Decision modes, Kev and the assistant's tools".
- Decisions:
  - The expected answers are plain SQL written for the test; the model never sees them.
  - A question counts as correct when the rows its `query_data` call returned equal the
    expected rows (4 decimals).
  - Gender and age are group-by only, with groups under 100 dropped (`HAVING COUNT(*) >= 100`).
  - Row limit 200; a 5-second limit through SQLite's progress handler.
- Problems: the first grading crashed on a null value; it now counts as a wrong answer.

### J. Phoenix tracing (optional, local) — ✅ Done
- Test (`test_j.py`, database copy, local Phoenix on port 6006):
  - **Off:** the workflow runs and no audit row has a trace id.
  - **On:** the workflow and an assistant question produced CHAIN (run and steps), LLM, AGENT
    and TOOL spans in Phoenix; 23 of 26 audit rows carry a trace id that matches a Phoenix
    trace, including every LLM row.
  - The API key, `Authorization` headers and image data appear in no span.
  - With Phoenix unreachable: 50 spans in 0.001 s, setup 0.28 s, the final flush at exit ~4 s,
    no exception.
- Changes: new `tracing.py`; spans in `llm.py` (`chat` wraps `_chat`), `kev.py`, `workflow.py`
  (run and step spans), `coordinator.py`, `assistant.py`, `outbox.py`; `db.log` stores the
  trace id; `requirements.txt`.
- README sections changed: "Decision modes, Kev and the assistant's tools" (tracing), "Setup".
- Decisions:
  - Package names checked: `arize-phoenix` 21.0.0, `arize-phoenix-otel` 0.17.2,
    `openinference-semantic-conventions` 0.1.43. None of the 111 dependencies changed numpy,
    pandas, SQLAlchemy or Streamlit.
  - `tracing.py` sets up the OpenTelemetry SDK with Phoenix's OTLP/HTTP endpoint and project
    attribute directly, instead of calling `phoenix.otel.register`: importing `phoenix.otel`
    took 7.8 s on every process start.
  - Spans are exported in batches and flushed at exit.
  - The trace id is set when the audit row is created, not when it's flushed. Rows are often
    flushed after their span has closed.
- Problems: the first test read spans with `px.Client`, which no longer exists; it now uses
  `phoenix.client.Client(...).spans.get_spans_dataframe`.

### F1 (again). Milestone 3 cases with Kev as the official mode — ✅ Done
- Test: `python eval/run_m3_cases.py` after H3 and the speed test, **9 of 9 pass**
  (`eval/results/2026-11-04/m3_cases.md`). This includes the new "Kev stopped" case: `refer`,
  `KEV_UNAVAILABLE`, 0 Qwen decision calls, and the officer's approval still executes once.
  The Qwen-mode run (8 of 8) is kept as `m3_cases_qwen.md`. The timeline images in `docs/` come
  from this run.
- Changes: `eval/run_m3_cases.py` (the Kev-stopped case; the second approval case accepts
  `escalated` as waiting for the senior officer; each case copies the real `loans.db`).
- README sections changed: "Evaluation" ("Milestone 3 test cases", new "Speed test" and
  "query_data accuracy").
- Decisions: with Kev, S06 at $30,000 is recommended `deny`, so the loan officer's approval
  also disagrees and the case is escalated (D2) rather than waiting in
  `awaiting_second_approval`. Both wait for the senior officer, and nothing was booked before
  them. The amount rule alone was tested in Part D.
- Problems: **found the cause of the extra "worker started" rows** (F1 above). After the first
  case, `os.environ["DATABASE_URL"]` pointed at that case's copy, and `load_dotenv` doesn't
  override a variable that is already set, so each later case copied the *previous case's*
  database. The cases were not isolated from each other; the real `loans.db` was never touched
  (checked: still 1 audit row, 0 applications). The real path is now read from `.env` itself
  once, and the restart case records exactly 2 worker and 2 dashboard starts. The earlier
  results (8 of 8 with Qwen) came from that chained setup; the Kev run above is the clean one.

Note on commits: Parts H and J share files (the tracing spans sit in `llm.py`, `kev.py`,
`workflow.py`, `coordinator.py` and `outbox.py`), so they were committed together, with the K4
speed test and the Kev rerun of the F cases. Part I was committed on its own; its chat-panel
display (`app/shared.py`) is in the H and J commit.

### K1. Extraction comparison — ✅ Done
- Test: `python eval/compare_m3.py --only extraction` (all 50 documents of S01 to S25). Fields
  correct: text layer 240/240 on the 48 PDFs (median 0.013 s per document); OCR 250/250 (median
  2.0 s); Qwen vision 250/250 (median 3.4 s). Documents needing the officer: 0/50 with the chain
  alone, 0/50 with the fallback.
- Changes: new `eval/compare_m3.py`; `documents.py` (`_png`: large pages as JPEG).
- README sections changed: "Evaluation" (new "Phase 3 comparisons"), "Design decision records".
- Decisions: vision is timed on every field, as in Milestone 2, so all three methods read the
  same documents.
- Problems:
  - **Found by K1: the vision fallback could not read photos.** In the first K1 run, Qwen vision
    scored 0/4 and 0/6 fields on the two photo-like images, each in under a second. A direct
    call showed why: the noisy photo became an 896 KB PNG, and the school server's nginx
    answered **HTTP 413 Request Entity Too Large**. `documents._png` now sends a page larger
    than 400 KB as JPEG (quality 85), downscaled in steps until it fits. S24 became 199 KB and
    S25 252 KB, and vision then read all 10 fields correctly. Clean PDF pages are unaffected:
    the largest of the 69 sample pages is 153 KB as PNG, so they are still sent as PNG.
  - In production this bug would have sent every photo straight to the officer (the text layer
    doesn't exist, OCR then vision). It was masked in G1 because OCR read both photos
    correctly, so the fallback never ran on them.
  - K1 was run again for extraction only after the fix; the table above is from that run.

### K2. Decision modes — ✅ Done
- Test: `python eval/compare_m3.py` on the same 20 snapshots (S01 to S20).
  - Validation passed: Kev 20/20, Mode A 20/20, A-tools 16/20.
  - Planted mismatches not approved: 5/5 for all three modes.
  - Median seconds: 2.88, 39.16, 11.18. Calls: 20, 20, 60.
  - Input tokens: 86,919, 118,255, 131,008. Output tokens: 0, 3,826, 12,271.
  - Recommendations (approve / deny / refer): Kev 7/12/1, Mode A 4/9/7, A-tools 3/6/11.
  - Agreement: B vs A 14/20, B vs A-tools 10/20, A vs A-tools 14/20.
  - 60 explanations exported unlabeled and shuffled (seed 2026) to `explanations_blind.csv`,
    with the key in `explanations_key.json`.
- Changes: `eval/compare_m3.py`; `coordinator.py` (snapshot tools, H2).
- README sections changed: "Evaluation", "Design decision records".
- Decisions: "planted mismatch caught" means not recommended `approve`. Kev's 0 output tokens
  reflect its interface: it returns scores, not text.
- Problems: the report records whether each A-tools answer passed validation, not why the 4
  failures failed. The reasons are in the run's audit rows, which were deleted with the
  database copy. Shown for the team as is.

### K3. `query_data` — ✅ Done
- Test: see Part I. Run 1 18/20; run 2 (exact category values in the tool description) 19/20.
- Changes, README, decisions: see Part I.
- Problems: none beyond Part I.

### L. Production design and cost — ✅ Done
- Test: `python eval/cost_model.py --samples 10 --shadow 5`. 10 of 10 applications completed
  through the inbox, the worker, a scripted page 4 approval (senior officer for escalated cases)
  and the outbox.
  - Per application: Kev decision 1 call, 4,504 input tokens, 2.94 s; Kev priority 1 call, 617
    tokens, 2.40 s; 0 vision calls. Shadow Mode A: 6,400 input and 206 output tokens, 42.35 s.
    Chat: 2.3 calls, 4,475 input and 420 output tokens per question.
  - Storage: 38,912 bytes of database and 4,019 bytes of documents. Receiver: 1 loan and
    1 notice each.
  - Officer review (scripted, test measurement): median 3.98 s.
  - Processing: median 20.7 s, slowest 56.3 s. Full case: median 80.6 s.
  - Prices looked up 2026-11-04 (`eval/prices/prices_2026-11-04.json`):
    - Qwen3.5-35B-A3B: 7 providers, $0.065 to $0.24 input and $0.75 to $1.80 output per
      million tokens.
    - Kev 4B: 2 providers, $0.042 input and $0 output.
    - BLS loan officer median wage: $36.87/h (May 2025).
  - Cost: official $0.000215 per application, $0.81 a month at 3,750 ($0.40 at 1,875, $1.61 at
    7,500). The `docs/production.md` diagram parses.
- Changes: new `eval/cost_model.py`, `eval/prices/prices_2026-11-04.json`, `docs/production.md`;
  `app/pages/4_Officer_review_queue.py` (case preselection fix).
- README sections changed: new "Production design and cost" (summary).
- Decisions:
  - Prices come from OpenRouter's public endpoint listings (`/api/v1/models/<id>/endpoints`),
    because the model pages show only one price, not the lowest and highest provider. Only
    model names were sent, never applicant data.
  - `qwen3.5:latest` has no identifiable listing, so it is left as a placeholder.
  - Only officer time is priced, as the inputs table says; compute, storage and external
    actions are reported as quantities.
  - The review time is labeled a test measurement, and the real figure is left for the team.
  - The strongest saving (shadow mode off or sampled) was chosen from the measured costs, with
    the 6 in 20 disagreements from Part K as its trade-off.
- Problems:
  - **Found a dashboard bug while measuring review time.** A case opened from the Operations
    page (or any `open_case` preselection) was shown only for the first script run. Page 4 then
    reruns to log "opened case", and on that rerun the selectbox's index went back to 0, so the
    *first* case in the queue was shown instead. In the first full measurement, 24 decision
    events were rejected by the state machine (decisions for cases in the wrong state), and only
    2 of 10 cases completed. Fixed with a keyed selectbox that keeps the choice. All 5 cases on a
    test copy now open as asked, and the rerun completed the cases (numbers above).
  - The first cost run found no receiver table: the scripted approvals had never reached the
    worker. The radio inside the decision form was being re-run before the submit click, which
    reset it. The script now sets the radio and clicks submit in one run, as a person would. The
    receiver counts are now read through `receiver.effects()`.

### M. Documentation — ✅ Done
- Test: all README diagrams parse and render (Mermaid 10.9.1 in headless Chrome): the workflow
  flowchart, the state diagram, the decision sequence diagram and the component diagram, plus
  the deployment diagram in `docs/production.md`. The README contains no mention of the build
  log.
- Changes: `README.md`, `eval/README.md`.
- README sections changed:
  - Updated: intro, "Features", "Workflow" (new diagram with events, the worker, approvals,
    the outbox and both decision modes; branch table; steps), "Run state and recovery",
    "Architecture" (component diagram with the human checkpoint, event source, state and logs,
    external services and the system boundary, implemented / simulated / planned legend;
    file tree; tables), "Setup" (worker, receiver, Kev, Phoenix, the evaluation scripts, the
    settings), "Limitations", "Next steps" (and the most important remaining limitation),
    "AI-use disclosure", "Project status".
  - New: "Decision modes, Kev and the assistant's tools", "Production design and cost", "What
    changed since Milestone 2".
  - "Design decision records": 4 updated (image cropping, `qwen3.5:35b`, numbers only from
    code, fixed workflow) and 6 new (Kev as the only official mode, summary-only decision,
    text and OCR first, outbox with idempotency keys, approvals bound to a content hash, Kev
    ordering the queue within rule tiers), each with its evidence.
- Decisions: the Milestone 2 evaluation results stay in the README as measured, labeled as
  produced by the Milestone 2 workflow.
- Problems: Mermaid sequence diagrams treat `;` as a statement separator; three messages were
  reworded.

### N. Final checks — ⚠️ Done with issues
- Test:
  - Regression, each on a fresh database copy: A1 and A2, B, C, D/E, D2, F2, G, H all PASS; all
    7 pages render (`test_pages`).
  - `eval/run_cases.py`: 6 of 6 pass (`eval/results/2026-11-04/cases.md`).
  - Milestone 3 cases: 9 of 9 (Part F, Kev).
  - The 41 original sample files still match `samples/originals.sha256`.
  - `uploads/` is empty and `inbox/` doesn't exist. The real `receiver.db` doesn't exist (only
    test copies were ever created).
  - `git log --all -- .env` prints nothing. No `.db`, `.env`, dataset or inbox file is tracked.
    The only tracked CSV is the generated `explanations_blind.csv`. `receiver.db`, `inbox/`,
    `uploads/` and `phoenix_data/` are ignored; `samples/` is committed.
- **Issue: the real `loans.db` has 3 test rows.** It now has 4 `audit_log` rows; it had 1.
  Rows 2 to 4, "llm call: debug vision" (2026-11-04 09:08 to 09:09 UTC), came from two ad-hoc
  checks I ran to diagnose the HTTP 413 photo bug (K1). I called `llm.chat` without a session,
  and the client then records its audit row through the default engine, which is the real
  database. They hold the model, purpose, token counts and duration only: no applicant data,
  no images, no key. The same first call ran the planned in-place schema migration on the real
  file, which saved a backup first (`loans.pre-migration-20261104T090859Z.db`, taken before
  these rows). Removing the rows means deleting from a non-empty, append-only table of the
  real database (stop condition 3), so they are left for the user to decide. All other tables
  of the real database are empty apart from `historical_loans` (45,000 rows).
- Changes: `eval/run_cases.py` (the fallback case is now "Kev and the LLM unavailable"; the
  "run twice" check counts finished steps, not audit rows); `eval/README.md`.
- README sections changed: none in this step.
- Decisions: two scratch tests (`test_h`, `test_f2`) were updated for the final design. With
  Kev as the only official mode, `DECISION_MODE=qwen` now yields an official Kev record, and
  cases are scored by Kev as they enter the queue.
- Problems: `test_de` relied on applications created by an earlier test in the same copy; it
  now has its own setup. `run_cases.py` flagged "steps run twice" because new steps write
  several audit rows each; it now checks "step finished" rows.

## Phase 3 summary

| Part | Step | Status | Note |
|---|---|---|---|
| A | A1 Run ID and token logging | ✅ Done | One run id on every row; tokens and images on every LLM row |
| A | A2 State machine | ✅ Done | 40 transitions; disallowed ones rejected and logged |
| B | Simulated receiver | ✅ Done | Idempotency, fault injection, lookup |
| C | C1 to C3 Events and the worker | ✅ Done | Dedupe, claim, reclaim after a kill |
| D | D1 to D4 Human oversight | ✅ Done | Roles, escalation, approvals bound to a content hash |
| E | Outbox | ✅ Done | Lookup before retry, failure and retry |
| F | F1 Milestone 3 cases | ✅ Done | 9 of 9 with Kev (8 of 8 earlier with Qwen); a test-isolation bug found and fixed |
| F | F2 Operations page | ✅ Done | Monitor colors and markers, drill-down, interventions |
| F | F3 Run timeline | ✅ Done | Lost confirmation and pending review exported to `docs/` |
| G | G1 Extraction chain | ✅ Done | Text, OCR, vision fallback, officer |
| G | G2 Consistency checks | ✅ Done | Three code checks, warning flags |
| G | G3 Snapshot and case summary | ✅ Done | |
| G | G4 Samples S21 to S25 | ✅ Done | Originals byte-identical (41 hashes) |
| H | H1 Mode A | ✅ Done | Evaluation and shadow only |
| H | H2 A-tools | ✅ Done | Evaluation only, tools read the snapshot |
| H | H3 Mode B, Kev | ✅ Done | The only official mode |
| H | H4 Shadow mode | ✅ Done | A disagreement escalates (no test sample disagreed) |
| H | H5 Queue priority | ✅ Done | Waiting-time fairness shows "not recorded" (the form collects no gender or age) |
| I | `query_data` | ✅ Done | 19 of 20 (18 of 20 in the first run) |
| J | Phoenix tracing | ✅ Done | Off and on tested; never breaks the app |
| K | K1 to K4 Comparisons and the speed test | ✅ Done | Kev 15 times faster; photo upload bug (HTTP 413) found and fixed |
| L | Production design and cost | ✅ Done | $0.000215 per application, $0.81 a month at 3,750; page 4 preselection bug fixed |
| M | Documentation | ✅ Done | |
| N | Final checks | ⚠️ Done with issues | 3 test rows in the real `loans.db` (see N) |

No required Milestone 3 test (Part F) is failing.

## Waiting for the user

1. **Speed test result:** Kev was faster (median 2.89 s vs 43.43 s per application), so by your
   rule Kev is now the only official decision mode. No decision is needed, but please review
   Part K's quality figures. Kev recommended `deny` on 4 cases the other modes referred (S01,
   S02, S08, S11), and the modes agreed on 14 of 20.
2. **3 test rows in the real `loans.db`** (`audit_log` rows 2 to 4, "llm call: debug vision").
   Choose one: leave them (they are labeled and hold no applicant data); or restore the
   pre-migration backup `loans.pre-migration-20261104T090859Z.db` (taken before the rows, but
   from before the schema migration, which reruns on the next start); or delete the three rows,
   which needs the append-only trigger lifted for that one statement.
3. Rate the 60 explanations in `eval/results/2026-11-04/explanations_blind.csv` blind (the key is
   in `explanations_key.json`).
4. Inputs marked _to be provided by the team_ in `docs/production.md`:
   - a real officer review time;
   - the number of chat questions per month;
   - the real notice and core banking systems and their fees, if any;
   - the `qwen3.5:latest` model size, for pricing.
5. Repository changes to confirm:
   - `.gitignore`: `docs/` → `docs/archive/`, `samples/` un-ignored, an exception for
     `explanations_blind.csv`.
   - New `.gitattributes` (`samples/** -text`).
   - `KEV_BASE_URL` in `.env` changed to `http://localhost:8000`.
   - `CLAUDE.md` left untracked.
6. Earlier points still open: the `PAY_FREQUENCY_INCONSISTENT` warnings on original samples
   (their statements always show 2 deposits), and the legal wording of the adverse action notice
   template.

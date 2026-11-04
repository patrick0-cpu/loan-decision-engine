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

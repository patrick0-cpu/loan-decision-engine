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

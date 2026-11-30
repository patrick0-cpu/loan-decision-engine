Phases 1 to 3: see `docs/archive/`.

# Build log: Phase 4 (before Milestone 4)

Started 2026-11-29. Before any change the real `loans.db` had 45,000 `historical_loans` rows,
9 `audit_log` rows and every other table empty; the real `receiver.db` had 1 `faults` row and no
request; `uploads/` was empty and there was no `inbox/` or `reports/`. Kev (port 8000) and d1
(port 8080) were already running, started by the user. The Phase 3 log was already in
`docs/archive/BUILD_LOG.md`; it was renamed `docs/archive/BUILD_LOG_phase3.md` without being
opened. An untracked `chimerax-candidate.exe` (318 MB, not part of the project) is left alone and
never committed. Every test below runs on a copy of `loans.db` in a temp folder (`loan_*`).

## Part A. Startup, shutdown and the school server

### A1. `run.py` as the supervisor — ✅ Done
- Test: `run.py` on a database copy (Kev and d1 already running): Kev and d1 reused and left
  running on exit, school server checked, `worker-main` started, Streamlit answered, the browser
  opened (`webbrowser.open` returned true), summary printed. Children run with
  `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`; their only console is the hidden `conhost`
  Windows gives such processes (no window).
- Changes: `run.py` rewritten as a foreground supervisor (`python run.py`, `--no-browser`,
  `run.py status`); the old background `start/stop/restart` commands are gone.
- README sections changed: "Setup" (the supervisor, Ctrl+C, `workers.py`, the worker by hand), the
  file tree.
- Decisions: a Kev or d1 that answers is reused and never stopped; before starting one, run.py
  checks the port isn't held by something else and that the command's `--port` matches the base
  URL (a mismatch otherwise waits for a health check that can never answer). Local models get 120 s
  (`LOCAL_MODEL_START_SECONDS`) to answer.
- Problems: the first wrong-URL test started a second Kev that bound port 8000 next to the user's
  (Windows allowed it) while run.py waited 180 s on port 8999; fixed with the port-match check
  (now fails in 4.6 s with the reason).

### A2. Terminal logs and Ctrl+C — ✅ Done
- Test (harness sends Ctrl+Break, which run.py handles like Ctrl+C, to run.py in its own process
  group): every line prefixed `[source HH:MM:SS]`; every startup step ends with `[success]` or
  `[failure]` and the summary says what a failure means. After Ctrl+C: worker-main finished and
  exited, Streamlit stopped, "port 8597 free", exit code 0, no process from the run left, Kev and
  d1 (not started by run.py) still answering. d1's port taken (a socket bound to 8091, answering
  nothing): `d1 on :8091 [failure] (4.0 s): port 8091 is taken by a program that doesn't answer
  d1's health check`, summary "the document check is skipped", dashboard still up. Wrong
  `KEV_BASE_URL` (8999): `[failure] (4.6 s): KEV_COMMAND starts Kev on port 8000, but
  KEV_BASE_URL is http://localhost:8999 (port 8999)`, summary "cases are recommended refer with
  KEV_UNAVAILABLE", dashboard still up.
- Changes: `run.py` (prefixed log, `Child` reader threads, startup summary, shutdown with a stop
  file, release of a busy worker's events, port checks; output reconfigured with
  `errors="replace"` so a child's character the terminal can't show never stops it); `worker.py`
  (stops between events when the stop file exists).
- README sections changed: "Setup".
- Decisions: workers stop between events (a stop file in `.run/`), so an application in progress
  finishes unless it takes longer than `WORKER_STOP_GRACE_SECONDS` (30); then the worker is
  stopped and its event released to pending at once (`events.release`) rather than waiting for the
  15-minute reclaim.
- Problems: see A1.

### A3. Cold starts on the school server — ✅ Done
- Test (`eval/latency.py`, the Appendix A method: one streamed chat request, TTFB to the first
  text chunk, the server's `load_duration`; audit rows to a database copy), `qwen3.5:35b`,
  2026-11-30 02:45 UTC, model not loaded at the start of each run:
  | | Cold TTFB | Load | Warm TTFB | Expires after |
  |---|---|---|---|---|
  | Before (no `keep_alive` sent) | 7.83 s | 7.70 s | 0.78 s | 30 min (server default) |
  | After (`keep_alive=10m`) | 7.73 s | 7.60 s | 0.87 s | 10 min |
  | After, with the startup warm-up | warm-up 9.08 s (background), then first request 1.01 s | | 0.85 s | 10 min |
- Changes: `llm.py` (`keep_alive` from `LLM_KEEP_ALIVE` on every request; `LLM_VERIFY_SSL=false`
  turns the certificate check off for the school server's session only; `loaded_models()`
  (`/api/ps`), `is_loaded()`, `warm_up()` with an audit row); `run.py` (warm-up in the background
  at startup when the model isn't loaded); new `eval/latency.py`; `.env` (`LLM_VERIFY_SSL=false`,
  `LLM_KEEP_ALIVE=10m` and the other Phase 4 settings).
- README sections changed: "Setup".
- Decisions: the code sent no `keep_alive` before, so the server's default applied; `/api/ps`
  shows this server's default is 30 minutes, longer than the specified 10. The setting is applied
  as specified and listed under "Waiting for the user". The model was unloaded with
  `keep_alive: 0` between the runs only after this test had loaded it (it wasn't loaded before),
  so no other user's loaded model was unloaded. The chat's "model loading" notice is built with
  the chat panel (Part D).
- Problems: none.

## Part B. Remove shadow mode

### B. Remove shadow mode — ✅ Done
- Test: `eval/run_m3_cases.py` with Kev, 9 of 9 pass (results in a temp folder, committed results
  and `docs/` images untouched). Import check of every changed module.
- Changes: `settings.py` (`SHADOW_*` and `shadow_runs` removed), `workflow.py` (`queue_shadow`,
  `shadow_decision`), `worker.py` (handler), `events.py` (`shadow_decision` type),
  `state_machine.py` (`shadow_disagrees`), `oversight.py` ("Modes disagree" conflict),
  `app/pages/6_Operations.py` (shadow view), `eval/` scripts (`SHADOW_MODE` settings;
  `cost_model.py` without `--shadow`, and with per-application Kev rows for Part C), `.env`,
  `.env.example`, `query.py` and `db.py` wording.
- README sections changed: "Features", "Workflow" (diagram, legend, branch table, steps table),
  "Application states" (diagram and table), "Human oversight" (escalation triggers), "Operations
  page", "Decision modes" (Kev's safeguards replace the shadow paragraphs), "Architecture"
  (component diagram, file tree), "Step contracts", "What changed since Milestone 2", "Design
  decision records" (Kev's safeguards; the snapshot record's evidence). The cost summary and
  `docs/production.md` follow the cost rerun without shadow mode (Part B, below).
- Decisions: `recommendations.mode` and `official` stay (every record is official now; older
  rows keep their values).
- Problems: none.

### B (continued). Cost and latency without shadow mode — ✅ Done
- Test: `python eval/cost_model.py --samples 10` on a database copy, no shadow mode: 10 of 10
  completed; processing median 7.3 s (slowest 12.7 s; was 20.7 s with half the cases shadowed);
  model cost $0.000215 per application (unchanged: Kev only); Kev decision median 6.37 s (2.94 s in
  Phase 3; Kev now shares the GPU with d1, under 1 GB of GPU memory free); Kev takes a median 8.7 s
  of a median 10.3 s of worker time per application.
- Changes: `eval/results/2026-11-30/cost_model.md` and `.json` (now with `per_application_rows`),
  `docs/production.md` (measured quantities, cost, other costs, strongest saving, latency),
  `app/pages/3_Score_an_applicant.py` and `4_Officer_review_queue.py` captions (`python run.py`).
- README sections changed: "Production design and cost".
- Decisions: the strongest cost-saving opportunity is now review time; the model path has no LLM
  call left to remove.
- Problems: none.

## Part C. Worker swarm

### C1. Workers on demand, limited by resources — ✅ Done
- Test: in the Part C run (below) the supervisor started application workers only while
  applications waited (`worker-1 started (pid …): 5 application(s) waiting, 1 of at most 2
  application workers`), each took the next application, and exited when none was left (`worker-2
  exited (code 0)`); worker ids are on the claimed events (`events.worker_id`). Resources found:
  32 cores, 15.63 GB, about 1 GB free, RTX 4070 Laptop GPU (8,188 MB, under 1 GB free); auto limit
  1 (`min(cpu 30, memory 0)`); Kev `total_slots` 4; Kev share 0.85 (median of the 10
  per-application rows of the 2026-11-30 cost run, then of the runs in `audit_log`).
- Changes: new `resources.py` (measure, `auto_limit`, `configured_limit`, `kev_slots`,
  `kev_share_from_audit`, `kev_share_from_cost_model`, `suggest`, `plan`); `run.py` (on-demand
  application workers, `max_workers` per event, stop files for extra workers, published state in
  `controls.supervisor_state`); `worker.py` (`--role main|app`, `--id`); `events.py`
  (`APPLICATION_TYPES`, `SUPERVISOR_TYPES`, `claim_next(only, exclude, worker_id)`,
  `pending_count`, `release`); `db.py` (`events.worker_id`, added by `ALTER TABLE ADD COLUMN`).
- README sections changed: "Events and the worker" (new "Workers" with both formulas).
- Decisions:
  - Memory reserve 1 GB (Streamlit measured at about 0.1 GB, an idle worker at 0.12 GB); memory
    per worker 0.5 GB until the supervisor has measured a working application worker's peak.
  - The GPU enters the limit through the CPU term (halved without a GPU), since workers only queue
    requests to Kev and d1.
  - `kev_share` falls back to the newest `cost_model.json` with per-application rows. The
    2026-11-04 file the spec names has only aggregates, so its runs without shadow mode can't be
    separated; the 2026-11-30 cost run (no shadow mode) added the per-application rows.
  - The automatic limit on this computer is 1 (about 1 GB free); the tests set
    `WORKERS_LIMIT=3`, which the spec allows as an override.
- Problems: none in C1.

### C2. Several workers on SQLite — ✅ Done
- Test (database copy, `WORKERS_LIMIT=3`, so suggested 2): the 5 `test_profiles/doc_check/`
  applications with 2 workers: every event processed exactly once (status done, 1 attempt, one
  application per event), no "database is locked" in the terminal, at most 2 application workers
  at once, and the same statuses, recommendations and flags as the rerun with 1 worker (T1, T2, T5
  approve; T3, T4 refer; all `in_review`).
- Changes: `bulk.py` (see C4).
- README sections changed: "Events and the worker" ("Workers").
- Decisions: none.
- Problems: the first run failed with "database is locked" when pressing Start: `bulk.start` held
  its write transaction open while `events.record` wrote on a second connection. Each write is now
  its own short transaction (record the event, then mark the row). A harness bug (a query helper
  that never closed its connections) also had to be fixed.

### C3. Control from the dashboard and the CLI — ✅ Done
- Test (third run, 5 applications with 3 workers selected): `python workers.py limit 1` at 3 s,
  the Operations page's "Pause starting workers" at 6 s, "Resume starting workers" once both
  running workers had finished their application and exited: running workers were marked "will
  exit after its current application (paused)"; no worker started while paused; after the resume
  `worker-6 started … 1 of at most 1`; all 5 events done once. The five controls appear in
  `audit_log` (step `workers`).
- Changes: `app/pages/6_Operations.py` ("Workers" section), new `workers.py`, `run.py`
  (`apply_controls`).
- README sections changed: "Setup" (`workers.py`), "Events and the worker".
- Decisions: worker controls are new event types the supervisor claims itself; the page and the
  CLI only record them (rule 16). The name typed on the Operations page goes into the audit row.
- Problems: none.

### C4. Bulk intake — ✅ Done
- Test (database copy, AppTest on page 3): `test_profiles/doc_check/` as a zip plus a set with a
  missing document (made in the temp folder) and a repeated `event_id`: the tab showed 7 rows (5
  valid, `doccheck-missing-doc` invalid with "bank statement file MISSING.pdf is missing",
  `doccheck-T1` duplicate) and no event existed. 2 workers selected, Start: 5 events with
  `max_workers` 2, all processed, never more than 2 application workers, every status in the table
  matching the database. "Open case" set `open_case` to the right application for every case, and
  page 4 then preselected it ("#2: Blake Moreno (test T2) · Review the recommendation"). "Run
  again" for the batch (1 worker): 5 new applications (`doccheck-T1-run2` to `doccheck-T5-run2`)
  with the same results; the first 5 unchanged.
- Changes: new `bulk.py`, new `app/bulk_tab.py`, `app/pages/3_Score_an_applicant.py` (two tabs,
  the bulk tab rendered first so the form tab's `st.stop()` can't hide it), `db.py`
  (`staged_applications`), `settings.py` (`staging_dir`), `worker.py` (links the staged row to its
  application), `.gitignore` (`staging/`, `reports/`, `mlflow/`, `mlruns/`).
- README sections changed: "Events and the worker" (new "Bulk intake"), the file tree.
- Decisions: staged sets live in their own table and folder and create no event until Start.
  Streamlit's AppTest can't drive a file upload, so the test stages through `bulk.stage` (what the
  upload button calls) and drives everything else on the page. The page-switch call itself can't
  run inside AppTest (it runs page 3 as the main script); the test checks the state it sets and
  page 4's preselection.
- Problems: two rows had the same label in the "one application" picker (a set and its
  duplicate), which hid the valid row's "Open case" button; labels now carry the row's state.

## Part D. Chat assistant

### D1. Right sidebar on every page — ✅ Done
- Test (real browser on a database copy): a question asked on Home, then "Portfolio overview"
  opened from the navigation: the question and answer were still in the panel. Every page calls
  `page_layout()`.
- Changes: `app/shared.py` (panel in a keyed container, sticky).
- README sections changed: "Decision modes, Kev and the assistant's tools" ("The chat panel").
- Decisions: the panel already rendered in a right-hand column on every page; it is now sticky.
- Problems: none.

### D2. Async tool calling — ✅ Done
- Test (database copy, S01 scored): "For application 1: what is the stored recommendation, and
  what is the stored risk score?" asked with the tools concurrent and then sequential: both turns
  called `get_recommendation` and `score_risk`; concurrent runs overlapped (started 2 ms apart),
  sequential ones didn't; the answers were identical; each audit row has `started_at`,
  `duration_seconds` and `parallel: 2`.
- Changes: `assistant.py` (`run_tools` with a thread pool, one session per tool, a 30 s timeout
  each, results and audit rows in the order asked; `execute_tool`; a `PARALLEL` switch for the
  test).
- README sections changed: "The chat panel".
- Decisions: the tool-call limit counts a turn's calls before they start, so a turn never goes
  past 6.
- Problems: the tools here take milliseconds, so the overlap is small; it is measured, not
  assumed.

### D3. Tools used — ✅ Done
- Test: the AppTest chat turn shows, under the answer, the model and each tool with what it was
  asked, its seconds and success (`query_data: source="applications", metric="count", … · 0.00 s`).
- Changes: `app/shared.py` (`show_tools_used`), `assistant.py` (`asked`, timing per call,
  `Answer.model`).
- README sections changed: "The chat panel".
- Decisions: the list sits in a collapsed "Tools used (n)" expander, so long answers stay readable.
- Problems: none.

### D4. Choosing the chat model — ✅ Done
- Test: `/api/tags` lists 20 models; `/api/show` reports capabilities for 18; `qwq:32b` and
  `embeddinggemma:latest` report none and failed the test tool call. Chips: 13 models, exactly the
  server's tool-capable list; the other 7 (`gemma3:27b`, `gemma3:latest`, `qwq:32b` and 4
  embedding models) never appear. Switching the chip to `llama3.1:latest` and asking put
  `"model": "llama3.1:latest"` in the next `llm call: assistant` audit row, and the tools-used list
  showed it. Browser: 13 chips with colored borders and uppercase labels; the selected chip filled
  (dark-theme screenshot); dots on the loaded models.
- Changes: `llm.py` (`tool_models` with the dated cache, `_show`, `_probe_tools`, `capable`),
  `app/shared.py` (`model_chips`, chip CSS), `assistant.py` (thinking only for models that report
  it).
- README sections changed: "The chat panel".
- Decisions: chips use `st.pills` with per-chip CSS; the "loaded" dot is part of the label. The
  dashboard caches the list for an hour; `run.py` refreshes it at startup.
- Problems: the test found two real bugs. (1) The assistant always asked for thinking, and
  `qwen2.5:32b` rejected the call (HTTP 400 "does not support thinking"); thinking is now sent only
  to models that report it. (2) A failed chat call's audit row was lost, because the assistant's
  session was never committed when the call raised; it is now committed first (rule 12). The
  selected chip's CSS first targeted the wrong attribute; Streamlit marks it
  `aria-checked="true"`.

### D5. Identifiers in Courier New — ⚠️ Done with issues
- Test: browser screenshots: inline identifiers (code) in Courier New; HTML tables with the id
  columns in Courier New and names in the normal font.
- Changes: `app/shared.py` (`id_table`, CSS for `code` and `.mono`), used for the bulk intake
  table, the workers list, approvals, outbox, receiver effects, recent errors and the run
  timeline.
- README sections changed: "The chat panel".
- Decisions: `st.dataframe` draws its cells on a canvas with one font (a pandas Styler font was
  checked and ignored), so read-only identifier tables render as HTML.
- Problems: the interactive grids that need row selection (the monitor's case list, page 4's
  queue) and the audit log page stay `st.dataframe`, so their identifiers are in the grid's font.
  Listed under "Waiting for the user".

## Part E. Review tool (chat)

### E. `create_review(period)` — ✅ Done
- Test: the nine Milestone 3 case databases (`run_m3_cases.py --keep`, 9 of 9 pass after Parts C
  and D): `create_review(engine, "all")` on each, and every fact compared with an independent query
  written separately on the same copy (applications and by status, median processing time,
  escalations, approvals executed and expired, outbox failures and retries, Kev's recommendations,
  officer decisions, events waiting, model calls): **all equal on all nine**; every number in the
  model's text was found in the facts (no unverified number, no error). Through the chat ("Create a
  review of the whole system for all time."): one `create_review` call, successful, 45.9 s, one
  file, the answer's numbers all from the tool result; the chat shows "Open the review" and a
  download button. The review HTML was checked in a browser.
- Changes: new `reports.py` (`facts`, `facts_rows`, `create_review`, `render`); `assistant.py`
  (`create_review` tool, `Answer.reports`, a 300 s timeout for it); `app/shared.py`
  (`show_report_link`); `.gitignore` (`reports/`).
- README sections changed: "Decision modes, Kev and the assistant's tools" ("The review tool",
  the tool table), the file tree.
- Decisions: periods are `today` (since 00:00 UTC), `week` (last 7 days), `month` (last 30 days)
  and `all`. Officer agreement counts each case's first decision against the recommendation shown
  then, on approve and deny recommendations (refer leaves the decision open and is counted
  separately). Officer cost uses the 10-minute estimate of `docs/production.md` per decision; the
  review time shown is the measured median of all recorded reviews. Missing facts go to the model
  as "not available".
- Problems: through the chat the review first hit the 30 s per-tool timeout (its text takes 30 to
  45 s), so the tool reported a timeout, the model called it again, and the timed-out threads still
  wrote their files (3 reviews for one question). `create_review` now has its own 300 s timeout. Its
  success was also misread, because the result always carries an `error` key (None when fine);
  fixed.

## Part F. Document check with d1

### F1. What d1 is asked — ✅ Done
- Test: format determined from the running service: `/openapi.json` and `/docs` 404; `/v1/models`
  lists `LiquidAI/d1-2B-GGUF:Q8_0` (input text, image, video; output "decisions"; `total_slots` 4);
  one request in the user's example shape with a generated SAMPLE image (no applicant data) and
  `choice` and `noul` questions: HTTP 200, `choice` answers with `choice`, `probabilities`,
  `confidence`, `noul` with a score, `usage.input_tokens` (905). Two images in one request: HTTP
  500 "input (557 tokens) is too large to process. increase the physical batch size (current batch
  size: 512)".
- Changes: new `doc_check.py` (client, questions, page images, combination, confirmation);
  `extraction.py` (`document_text`, the parser's text kept for the name match).
- README sections changed: "Decision modes" ("The document check (d1 2B)").
- Decisions: one page per request (the batch limit), pages combined in code: type from page 1;
  another person's name only when no page shows the applicant; quality from the first page with a
  problem. Only choice questions (no free text). PDF pages rendered at scale 1.2, photos as they
  are, both fitted to 1,000 px and sent as JPEG. Each request: a 120 s timeout
  (`D1_TIMEOUT_SECONDS`), one retry on a connection error, an audit row (actor `d1`, the answers,
  tokens, seconds; never the image).
- Problems: none.

### F2. Code confirms (rule 25) — ✅ Done
- Test: see F3.
- Changes: `doc_check.py` (`check`), `workflow.py` (step 3b after extraction, before the
  calculations and rules, once per run), `db.py` (flag source `document`, widened in place as rule
  24 allows), reason-code texts in `oversight.py` (notices), `app/shared.py` (the applicable rule on
  page 4) and `assistant.py`.
- README sections changed: "Workflow" (diagram, branch table, steps table), "Decision modes".
- Decisions: the type is confirmed against the text or OCR parser's own result (the
  `read by …` audit row's `found`), not the merged result after the vision fallback, so the
  fallback can't "find" pay-stub fields on another document. Missing fields on a document of the
  wrong type don't count as a separate quality finding. The name match ignores case, spacing and
  punctuation, and accepts the name with or without a trailing note in parentheses.
- Problems: an edit wrote a real line break into a string literal in `extraction.py` (the shell
  turned `\\n` into a newline); found by the smoke test and fixed, and every project file was then
  compiled to check for the same problem elsewhere (none).

### F3. Test — ✅ Done
- Test (database copy, the five applications through the bulk intake and the real supervisor, 2
  workers = the suggested number with `WORKERS_LIMIT=3`):
  | Test | Slot flags (pay stub / bank statement) | Expected | d1 on the document under test | d1 s |
  |---|---|---|---|---|
  | T1 | none / none | none / none | pay stub 0.97, applicant 0.97, complete | 2.4 |
  | T2 | `DOCUMENT_TYPE_MISMATCH` / none | same | type bank statement 0.94 (code: no pay-stub field found) | 4.7 |
  | T3 | `DOCUMENT_NAME_MISMATCH` / none | same | another person 0.995 (code: "Casey Nguyen (test T3)" not in the text) | 2.4 |
  | T4 | `DOCUMENT_UNREADABLE` / none | same | cut off 0.78 (code: gross pay needs review) | 2.4 |
  | T5 | none / `DOCUMENT_TYPE_MISMATCH` | same | type other 0.82 (code: no bank-statement field found) | 2.4 |
  All 10 slots match `expected.json`. d1 seconds per document: median 4.7 s with 2 workers sharing
  d1 (bank statements have 2 pages). Then S01 to S25 in process: **no document flag on any of the
  50 documents** (no false alarm); d1 median 2.4 s per document (one page 2.4 s, two pages 4.8 s).
  The Milestone 3 cases with the document check in the workflow: see the final checks (J).
- Changes: `test_profiles/doc_check/` committed as provided (fictional, marked SAMPLE).
- README sections changed: "Decision modes" (the test results).
- Decisions: none.
- Problems: none.

## Part G. MLflow replaces Phoenix

### G. MLflow tracing — ✅ Done
- Test (database copies, S01 through the workflow and one chat question each):
  - Off: no trace id written (the one trace id in the copy is an older row of the real database).
  - On (local SQLite store): 35 of the 39 audit rows of the run and the question carry a trace id;
    MLflow holds the run's trace, its root span `workflow run` (attributes `run_id`,
    `application_id`, `status`) with the spans of every step, `kev: decision`, `kev: priority` and
    `d1: document check`, and the question's trace (`assistant`, `llm: assistant`); the workflow
    trace id equals the audit rows'. No span holds the key, a `Bearer` header or base64 image data.
  - MLflow unreachable (`MLFLOW_TRACKING_URI=http://localhost:5999`): the run (in_review) and the
    question completed.
  - UI: `mlflow ui` on the store answered `/health` OK and listed the experiment's 3 traces
    (screenshot checked). `run.py` with `MLFLOW_ENABLED=true`: `mlflow [success] (11.7 s): UI at
    http://localhost:5008`, in the summary, and "mlflow stopped; port 5008 free" on Ctrl+C.
- Changes: `tracing.py` rewritten on MLflow (same `span`/`set`/`error`/`current_trace_id`
  interface, so no caller changed; `log_run` and `log_result_file` for the evaluation scripts;
  retries off and a 5 s timeout so an unreachable server fails fast); `eval/run_m3_cases.py`,
  `run_cases.py`, `cost_model.py`, `latency.py`, `speed_test.py`, `compare_m3.py`,
  `run_query_eval.py` (log their result file as an MLflow run when enabled); `workflow.py` (the
  root span's input names the application and run); `settings.py`, `.env`, `.env.example`
  (`PHOENIX_*` removed, `MLFLOW_ENABLED`, `MLFLOW_PORT`, the other Phase 4 settings),
  `requirements.txt` (Phoenix and OpenInference out; `mlflow>=3.18`, `psutil` in); `.gitignore`
  (`mlflow/`, `mlruns/`). Packages: `mlflow` 3.18.0 installed; `arize-phoenix` (and its client,
  evals, otel, sqlean), `openinference-*` and the leftover `strawberry-graphql` uninstalled; `pip
  check` clean. The local Phoenix data folder (`phoenix_data/`, 27 MB of Phase 3 test traces) was
  deleted.
- README sections changed: "Features", "Decision modes" ("Tracing"), "Architecture" (component
  diagram node, file tree), "Setup" (MLflow, settings, ignored files), "Responsible use", "What
  changed since Milestone 2", "Project status"; `docs/production.md` (deployment, reliability,
  records).
- Decisions: the default store is a local SQLite file, so tracing works with the UI stopped; the
  UI only reads it. MLflow's own spans come from `mlflow.start_span` (no autolog), with inputs
  and outputs set from the text attributes.
- Problems: the first UI check waited for the page to go idle, which the MLflow UI never does (it
  polls); it now waits for the page to load.

## Part H. Model benchmarks (documentation)

### H1. Published score against cost — ⚠️ Done with issues
- Test: `docs/benchmarks.png` checked (three markers of different shape and color, legend at the
  top, the title naming the benchmark, axes "Score" and "Cost (USD per million tokens)", plain
  background); every number in `docs/benchmarks.md` cited with its URL and the date looked up.
- Changes: new `docs/benchmarks.md`, `docs/benchmarks.png`,
  `eval/prices/openrouter_chat_models_2026-11-30.json` (the price lookup).
- README sections changed: new "Model benchmarks".
- Decisions: prices are each model's lowest listed provider input and output price from
  OpenRouter's `/endpoints` listing, the x axis their average. Model identities come from the
  school server's `/api/show` (`qwen3.5:latest` is 9.7B, so Qwen3.5 9B; `gemma3:latest` is 4.3B,
  so Gemma 3 4B; `devstral:latest` 23.6B is Devstral Small), not from tag names. The score is the
  Artificial Analysis Intelligence Index from its article "Sub-32B Open Weights" (2026-04-13): the
  only public source found that states a score for more than one of these models on one index.
- Problems: one benchmark covering most of these models wasn't found. The Artificial Analysis
  leaderboard page showed no usable score for most of them (and a value for gpt-oss-120b that
  contradicts the article); the Arena text leaderboard lists 8 of them only by rank (scores are
  shown only for its top 15, and model pages have unguessable addresses); the article scores 3 of
  the 16 chat models, two of them as "~24". The graph therefore has 3 points; the other 13 are
  listed under it with their prices where a listing exists. Listed under "Waiting for the user".

### H2. Latency table — ✅ Done
- Test: the table reproduces Appendix A (both tests; `qwq:32b` "not measured"; the four embedding
  models marked "embedding model") plus the A3 measurements of `qwen3.5:35b`.
- Changes: `docs/benchmarks.md`.
- README sections changed: "Model benchmarks".
- Decisions: none.
- Problems: none.

## Part I. File organization

### I. A clearer layout — ✅ Done
- Proposal and mapping (old → new, all moves with `git mv`, so history is kept):
  | Old | New |
  |---|---|
  | `assistant.py`, `bulk.py`, `calculations.py`, `consistency.py`, `coordinator.py`, `db.py`, `decision.py`, `doc_check.py`, `document_reader.py`, `documents.py`, `events.py`, `extraction.py`, `kev.py`, `llm.py`, `monitor.py`, `operating_cost.py`, `outbox.py`, `oversight.py`, `query.py`, `queue_priority.py`, `reports.py`, `resources.py`, `risk_scorer.py`, `settings.py`, `snapshot.py`, `state_machine.py`, `timeline.py`, `timeline_chart.py`, `tracing.py`, `validation.py`, `workflow.py` | `loan_system/<same name>.py` (a package, imported as `loan_system.<module>`) |
  | `receiver/` | `loan_system/receiver/` |
  | `train_ebm.py` | `scripts/train_ebm.py` (its `FEATURES` and `PROTECTED` lists moved to the new `loan_system/features.py`, which the scorer imports) |
  | `make_samples.py` | `scripts/make_samples.py` |
  | `run.py`, `worker.py`, `workers.py`, `load_data.py` | unchanged (the entry points stay at the root, so `python run.py` and the other commands keep their form; `load_data.py` is not modified) |
  | `app/`, `eval/`, `docs/`, `samples/`, `test_profiles/` | unchanged |
- Test: every Python file compiles; all 34 package modules import; the EBM loads from the new
  paths (`ebm-20261011T230951Z`) and the project root resolves to the repository (`db`,
  `settings`, `resources`, `operating_cost`, `tracing`, `risk_scorer`, the receiver and
  `train_ebm` find `.env`, `models/`, `receiver.db`); `--help` of every script and eval script;
  `scripts/train_ebm.py --check` (loan_status = 1 is default); `scripts/make_samples.py` into a temp
  folder reproduced all 41 original files byte for byte (`samples/originals.sha256`); all 7 pages
  render; `python run.py` started (Kev and d1 reused, worker-main, Streamlit) and stopped cleanly
  with Ctrl+C; `workers.py status` and `run.py status` work; Milestone 3 cases 9 of 9; `eval/run_cases.py` 6 of 6.
- Changes: imports rewritten in every module, entry point, dashboard page and eval script (only
  `import` and `from` statements, never strings); project-root paths of the moved modules one level
  up; `scripts/` put the project root on the import path; the commands named in messages and
  docstrings (`python scripts/train_ebm.py`, `python scripts/make_samples.py`).
- README sections changed: the file tree, "Setup" (commands), "Test data", "Step contracts";
  `eval/README.md`.
- Decisions: the entry points stay at the root rather than in `scripts/`, because `run.py` and the
  tests start `worker.py` by path and the documented commands keep working unchanged; the
  dashboard keeps its folder name (`app/`); `train_ebm.py` became a script, so the feature list it
  shared with the scorer moved into the package.
- Problems: `risk_scorer` imported `FEATURES` from `train_ebm`, which the first rewrite didn't
  cover (it moved to `scripts/`); fixed with `loan_system/features.py`. `eval/run_query_eval.py`
  has no `--help`, so the smoke test started a full query evaluation (on a database copy); it was
  stopped.

## Part J. Documentation and final checks

### J. Documentation and final checks — ✅ Done
- Test:
  - Regression after Part I: Milestone 3 cases 9 of 9; `eval/run_cases.py` 6 of 6 (the "Kev and
    the LLM unavailable" case now also shows `CRITICAL_FLAG:DOCUMENT_NAME_MISMATCH`: that case
    submits the form as "Eval Kev down" with Jordan Novak's documents, so the document check is
    right); all 7 pages render; all 5 Mermaid diagrams render (Mermaid 10.9.1, headless Chrome);
    `python run.py` starts and stops cleanly.
  - The real `loans.db`: no new row (45,000 `historical_loans`, `audit_log` still 9 rows, max id 9,
    every other table empty, including the new `staged_applications`); the real `receiver.db`: 0
    requests, its 1 `faults` row. Schema only: the `events.worker_id` column and the empty
    `staged_applications` table were added, and the empty `flags` table took the new source
    `document`, as rule 24 allows.
  - `uploads/` empty; no `inbox/`, `reports/` or `staging/`; `uploads/`, `inbox/`, `reports/`,
    `staging/`, `mlflow/`, `mlruns/`, `.run/`, the databases and `.env` are git-ignored;
    `git log --all -- .env` prints nothing.
- Changes: `app/pages/3_Score_an_applicant.py` (the sentence starting "Gender and age" removed,
  nothing else on the page changed); README: the component diagram with the supervisor, the
  workers, d1, MLflow and the staged queue; "What changed since Milestone 3" with the reason for
  each change; design decision records for removing shadow mode, the d1 document check with code
  confirmation, MLflow over Phoenix, and several workers on SQLite; the settings table; the
  project status; `docs/production.md` (deployment view with the supervisor and d1). The other
  README sections named in Part J (the supervisor and terminal logs, workers, bulk intake, the
  chat panel, tools used, model chips, the review tool, the d1 check, MLflow, the benchmarks) were
  written in their parts.
- README sections changed: "Architecture", "What changed since Milestone 3" (new), "Design
  decision records", "Setup" (settings), "Project status".
- Decisions: the remaining caption on the Score page now starts "Neither are employment
  experience…", as the spec asked for removing only that sentence.
- Problems: none.

## Phase 4 summary

| Part | Step | Status | Note |
|---|---|---|---|
| A | A1 Supervisor | ✅ Done | Kev and d1 reused or started; port-match check |
| A | A2 Terminal logs and Ctrl+C | ✅ Done | `[success]`/`[failure]` per step, summary, nothing left running |
| A | A3 Cold starts | ✅ Done | Cold 7.8 s, warm 0.8 s; warm-up 9.1 s at startup; server default keep_alive is 30 min |
| B | Remove shadow mode | ✅ Done | Processing median 20.7 s → 7.3 s; M3 9 of 9 |
| C | C1 Workers on demand | ✅ Done | Auto limit 1 on this computer (about 1 GB free) |
| C | C2 Several workers on SQLite | ✅ Done | Exactly once, no lock error (one nested write fixed) |
| C | C3 Controls | ✅ Done | Page and CLI; no worker started while paused |
| C | C4 Bulk intake | ✅ Done | Staged queue, Start, Run again, progress |
| D | D1 Chat panel | ✅ Done | Sticky; conversation kept across pages |
| D | D2 Tools at the same time | ✅ Done | Overlap measured; same answer |
| D | D3 Tools used | ✅ Done | |
| D | D4 Model chips | ✅ Done | 13 tool models from `/api/show`; 2 bugs fixed (thinking, lost audit row) |
| D | D5 Courier New | ⚠️ Done with issues | Interactive grids and the audit log stay in the grid font |
| E | Review tool | ✅ Done | Every fact equal to an independent query on 9 copies |
| F | F1 to F3 d1 document check | ✅ Done | 10 of 10 slots as expected; 0 false alarms on 50 documents |
| G | MLflow | ✅ Done | On, off, unreachable, UI |
| H | H1 Score vs cost | ⚠️ Done with issues | Only 3 of 16 chat models have a score on one public index |
| H | H2 Latency table | ✅ Done | |
| I | File organization | ✅ Done | `loan_system/` package, `scripts/`; full regression passes |
| J | Documentation and final checks | ✅ Done | No new rows in the real databases |

No required test is failing.

## Waiting for the user

1. **`keep_alive`:** the school server's own default keeps a model loaded for 30 minutes
   (`/api/ps` after a request without `keep_alive`); `LLM_KEEP_ALIVE=10m`, as specified, shortens
   that. Keep 10m, or raise it to 30m?
2. **The automatic worker limit is 1 on this computer:** about 1 GB of its 15.6 GB was free while
   Kev, d1 and the other programs ran, so the memory term gives 1. The tests used
   `WORKERS_LIMIT=3`. Set a number in `.env`, or keep `auto`.
3. **Benchmarks (H1):** no single public benchmark scoring most of the 16 chat models was found;
   the graph has 3 points (Artificial Analysis, 2026-04-13). If the team has a source (or wants
   ranks from the Arena text leaderboard, which lists 8 of the models), the graph can be redrawn.
4. **Identifiers in Courier New (D5):** the monitor's case list, page 4's queue and the audit log
   page use Streamlit's grid, which draws every cell in one font. Making them HTML tables would
   lose row selection on the first two.
5. **Kev is slower with d1 on the same GPU:** Kev's decision request took a median 6.4 s in the
   2026-11-30 cost run against 2.9 s in Phase 3, with under 1 GB of GPU memory free.
6. **Playwright** was used for the screenshots and the browser tests (pip, in the venv); it isn't
   in `requirements.txt`. `CLAUDE.md` stays untracked.
7. Still open from before: the 9 `audit_log` rows in the real `loans.db` (test rows 2 to 4 from
   Phase 3, service starts and one chat question), and the legal wording of the notice templates.

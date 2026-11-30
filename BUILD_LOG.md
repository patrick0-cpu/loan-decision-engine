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


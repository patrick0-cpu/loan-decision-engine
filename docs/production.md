# Production design and cost

This document uses only facts from this project and the team's stated inputs. Where a figure
needs information the project doesn't have, it says _to be provided by the team_ and what is
needed. Measured figures come from `eval/cost_model.py` (`eval/results/2026-11-04/cost_model.md`),
the Milestone 3 cases, the speed test and the Part K comparisons; prices from
`eval/prices/prices_2026-11-04.json`, each with its URL and the date it was looked up.

## Deployment view

**Today** everything except the LLM runs on the team's computer. The production placement uses
the team's input: the same setup, with changes marked **planned** only where this design
requires them.

```mermaid
flowchart LR
  subgraph PC["The team's computer (system boundary)"]
    DASH["Dashboard process<br/>streamlit run app/Home.py<br/>records events only"]
    WORK["Worker process<br/>python worker.py<br/>workflow, timers, outbox"]
    KEV[("Kev 4B · llama.cpp<br/>localhost:8000<br/>next to the worker")]
    PHX[("Phoenix (optional)<br/>localhost:6006")]
    subgraph ST["State and logs"]
      DB[("loans.db (SQLite, WAL)<br/>results, events, approvals, outbox,<br/>audit_log append-only")]
      UP[("uploads/ · applicant files")]
      IN[("inbox/ · incoming JSON")]
      MOD[("models/ · EBM")]
    end
    subgraph SIM["Simulated external systems"]
      RCV["receiver/ · notice service + core banking"]
      RDB[("receiver.db")]
    end
  end
  LLM[("School LLM server · Ollama API<br/>outside the team's control")]
  DBS[("Database server<br/>PLANNED: only if several workers run at once")]:::planned
  DASH -->|"events"| DB
  WORK <-->|"claims events, writes results"| DB
  WORK --> UP & MOD
  IN --> WORK
  WORK -->|"typed questions"| KEV
  WORK -->|"vision fallback, shadow mode"| LLM
  DASH -->|"chat assistant"| LLM
  WORK -->|"send_notice, book_loan, lookup"| RCV --> RDB
  WORK -.->|"traces"| PHX
  DB -.-> DBS
  classDef planned fill:#f2f2f2,stroke:#898781,stroke-dasharray: 2 3,color:#52514e
```

| Component | Runs today | Production placement (team input) |
|---|---|---|
| Dashboard | Streamlit process on the team's computer | Same; a separate process from the worker (Part C) |
| Worker | `python worker.py`, one process | Same, one worker. **Planned:** a database server if several workers run at once |
| `loans.db` | SQLite file next to the code (WAL mode) | Same with one worker; database server planned for several |
| `receiver.db` | SQLite file of the simulated receiver | Same: the notice service and core banking are simulated by `receiver/`; no real systems or fees are in scope |
| `uploads/`, `inbox/` | Folders on the team's computer | Same |
| Kev 4B | llama.cpp server on `localhost:8000` | Next to the worker |
| LLM | School server (`qwen3.5:35b`), outside the team's control | Same |
| Phoenix | Optional, `localhost:6006` | Same, optional |

State lives in `loans.db` (every result, event, approval and outbox action) and `uploads/`; the
official record of what happened is `audit_log`; the receiver's effects are in `receiver.db`.

## Measured quantities

From `python eval/cost_model.py --samples 10 --shadow 5`
([`cost_model.md`](../eval/results/2026-11-04/cost_model.md)). Ten sample applications (S01 to
S10) went through the inbox and the worker in the official setup (Kev, hybrid extraction). Each
was opened and approved on page 4 by a scripted officer in Streamlit's AppTest, escalated cases
by a scripted senior officer, and the worker carried out the actions. All 10 completed. The
first 5 also ran Qwen Mode A as the shadow mode, to measure it. Three chat questions measured the
assistant.

**Model operations per completed application** (official path):

| Operation | Calls | Input tokens | Output tokens | Images | Retries | Seconds |
|---|---|---|---|---|---|---|
| Kev decision (Mode B, Q1 to Q3) | 1.0 | 4,504 | 0 | 0 | 0 | 2.94 |
| Kev queue priority (2 questions) | 1.0 | 617 | 0 | 0 | 0 | 2.40 |
| Qwen vision fallback | 0 | 0 | 0 | 0 | 0 | 0 |
| *Qwen Mode A, shadow only (per shadowed application)* | 1.0 | 6,400 | 206 | 0 | 0 | 42.35 |
| *Chat assistant, per question* | 2.3 | 4,475 | 420 | 0 | | 3.3 to 6.2 |

No vision call was needed for these 10 applications: the text layer read every field. In Part K,
vision was 250/250 on all 50 documents at a median 3.4 s per document; the chain needed it for 0
of the 50.

**Other quantities per application:**
- **Kev requests:** 2 (decision and priority), 5.3 s together.
- **Storage:** 38,912 bytes of database growth and 4,019 bytes of uploaded documents. Rows
  per application: audit_log 47.5, extracted_fields 12, kev_judgments 11.1, events 4.4,
  calculations 3, documents 2, approvals 2, outbox 2, flags 1.5, recommendations 1.5,
  officer_reviews 1.4, applications, risk_scores and snapshots 1 each.
- **External actions:** 1 loan booked and 1 notice sent per approved application (receiver
  counts; 20 confirmations for 10 applications).
- **Officer review time:** median 3.98 s from "opened case" to decision, measured with the
  scripted officer, so a **test measurement, not a production figure**. For the cost, the team
  uses **10 minutes per case (low 5, high 20), estimated from the review steps on page 4**
  (read the proposed action and the evidence, check each flag against its rule, check the
  documents, read the notice text, record the decision). The Operations page shows the live
  median from the audit log once real reviews are recorded.

## Cost of model operations

**The actual situation:** the school server and Kev currently cost the team nothing per call.

**The same models priced by hosted providers on OpenRouter**, looked up on 2026-11-04 from
OpenRouter's public endpoint listings
(`https://openrouter.ai/api/v1/models/<model>/endpoints`, the same data as the model pages
`https://openrouter.ai/qwen/qwen3.5-35b-a3b/providers` and
`https://openrouter.ai/jaredpalmer/kev-4b/providers`), in USD per million tokens:

| Model here | OpenRouter listing | Providers | Input, lowest to highest | Output, lowest to highest |
|---|---|---|---|---|
| `qwen3.5:35b` | `qwen/qwen3.5-35b-a3b` (Qwen3.5-35B-A3B) | 7 (Darkbloom, DeepInfra, Parasail, Venice, Alibaba, AtlasCloud, SiliconFlow) | $0.065 to $0.24 | $0.75 to $1.80 |
| Kev 4B | `jaredpalmer/kev-4b` (Kev 4B) | 2 (Phala, SiliconFlow) | $0.042 to $0.042 | $0 |

`qwen3.5:latest` isn't priced: no code path calls it. It is only `LLM_MODEL`'s value, used
when `LLM_MODEL_ACTIVE` isn't set, and an example model in `eval/run_cases.py --compare` (the
Milestone 2 model comparison). Every LLM call measured here used `qwen3.5:35b`.

These are prices for the same models from hosted providers, **not the school's cost**. The school
server runs a quantized version, and token counts, especially for images, may differ between
services, so the result is an estimate.

| Per completed application | Lowest | Highest |
|---|---|---|
| Official model operations (Kev decision + priority) | $0.000215 | $0.000215 |
| Shadow Mode A, per shadowed application | +$0.000570 | +$0.001906 |
| Official + sampled shadow mode (`SHADOW_MODE=sample`, 1 in 10, the chosen setting) | $0.000272 | $0.000406 |
| One chat question | $0.000606 | $0.001831 |

**Monthly,** official path, volume × cost per application (team's volume input: the 45,000
historical loans treated as one year):

| Volume | Applications per month | Shadow off | Shadow sampled, 1 in 10 (chosen) | Shadow on every case |
|---|---|---|---|---|
| Team assumption | 3,750 | $0.81 | $1.02 to $1.52 | $2.94 to $7.95 |
| Half | 1,875 | $0.40 | $0.51 to $0.76 | $1.47 to $3.98 |
| Double | 7,500 | $1.61 | $2.04 to $3.04 | $5.89 to $15.91 |

Both Kev providers list the same price, so the official cost is one number rather than a range.
**Chat:** no monthly estimate (the number of questions isn't known). The cost per question is
$0.000606 to $0.001831, so a month costs questions × $0.000606 to $0.001831; the Operations page
shows the chat cost so far this month from the logged token counts.

## Other costs

| Category | Component | Measured quantity | Price |
|---|---|---|---|
| Compute | Worker process | Median 20.7 s per application end to end in the cost run (5.3 s of it Kev; 5 of the 10 cases also ran the shadow Qwen call, median 42.4 s, which now runs after the case is in review) | Not priced (team input: report as a quantity) |
| Compute | Dashboard process | One Streamlit process | Not priced |
| Compute | Kev 4B (llama.cpp) | 2 requests, 5.3 s per application | Not priced (runs on the team's computer) |
| Compute | School LLM server | 0 vision calls per application here; 2.3 calls per chat question | Not priced (school server) |
| Storage | `loans.db`, `uploads/` | 38,912 + 4,019 bytes per application | Not priced (measured size only) |
| External actions | Notice service, core banking | 1 booking + 1 notice per approved application | Not priced: both are simulated by `receiver/`; no real systems or fees are in scope |
| Officer review time | Loan officer | 10 minutes per case (low 5, high 20), estimated from the review steps on page 4; the scripted test officer took a median 3.98 s | BLS median wage for loan officers, **$36.87 per hour** (May 2025; https://www.bls.gov/ooh/business-and-financial/loan-officers.htm, looked up 2026-11-04); see the table below |

**Officer cost,** review minutes × wage / 60, at $36.87 an hour:

| Review time per case | Per case | Per month at 1,875 | At 3,750 (team assumption) | At 7,500 |
|---|---|---|---|---|
| Low, 5 minutes | $3.07 | $5,760.94 | $11,521.88 | $23,043.75 |
| **Estimate, 10 minutes** | **$6.15** | **$11,521.88** | **$23,043.75** | **$46,087.50** |
| High, 20 minutes | $12.29 | $23,043.75 | $46,087.50 | $92,175.00 |

The review times are estimated from the review steps on page 4, not measured with real
officers.

## Strongest cost-saving opportunity

**The chosen setting: sampled shadow mode** (`SHADOW_MODE=sample`, `SHADOW_SAMPLE_EVERY=10`).
Kev is the only official mode; on every 10th application (by id) Qwen Mode A also runs on the
same snapshot as an unofficial second opinion, after the case is in the review queue, and a
disagreement escalates the case to the senior officer if no officer has decided it yet. The
measured cost of the three settings:

| Shadow mode | Model cost per application | Monthly at 3,750 | Added processing time | Second opinion |
|---|---|---|---|---|
| Off (`false`) | $0.000215 | $0.81 | none | none |
| **Sampled, 1 in 10 (`sample`, chosen)** | **$0.000272 to $0.000406** | **$1.02 to $1.52** | **none (42.4 s median of worker time on 1 case in 10, after the case is in review)** | **on 10% of cases, and an agreement rate over time** |
| Every case (`true`) | $0.000785 to $0.002121 | $2.94 to $7.95 | none (42.4 s median of worker time on every case, after review) | on every case |

Shadow on every case costs 3 to 9 times the official model operations; sampled, it adds 27% to
89%. Neither delays a case: the shadow call runs after the case is in the review queue, so the
officer can start at once. Its time (a median 42.4 s per call in the cost run) is worker time
while the case waits for the officer. The one effect on the queue: a disagreement found after
the officer has opened the case moves it to the senior officer, unless the officer has already
decided.

The trade-off, from Part K: Kev and Qwen disagreed on 6 of 20 snapshots. With every case shadowed,
every disagreement reaches the senior officer; sampled, about 1 in 10 of them does, and the other
cases rely on Kev alone, with the officer deciding every case. The sample still measures how often
the modes agree (shown on the Operations page), so a drift in Kev's recommendations shows up over
time.

Text-and-OCR-first extraction is already in place. It avoided every vision call here (0 of 50
documents in Part K needed one, against 2 image calls per application in Milestone 2).

At any of these prices, model operations are small next to officer time: at the 10-minute
estimate, a review costs $6.15, more than 15,000 times the sampled model cost per application
($0.000406 at the highest price). Fewer cases needing a long review would save far more than any
change to the model calls, but the officer decides every case by design (rule 3).

## Latency and reliability

**Measured completion times against the team's targets:**

| Target (team input) | Measured | Met? |
|---|---|---|
| Processing (submitted → recommendation ready) under 2 minutes | Median 20.7 s, slowest 56.3 s in the cost run (10 applications; 5 then ran the shadow Qwen call before the hand-over, an ordering since changed). The shadow call now runs after the case is in review: in the ordering test, three shadowed cases each reached `in_review` in about 6 s. Kev decision alone 2.9 s median (speed test, 20 snapshots, slowest 3.3 s) | **Met** |
| Full case (submitted → decision carried out) within 48 hours | Median 80.6 s, slowest 304.7 s with a scripted officer | **Met in the test**; with real officers it depends on their review time and the escalation path (the review deadline escalates a case after 48 h) |

**Every timeout and retry limit in the code:**

| Where | Limit |
|---|---|
| LLM calls (`llm.chat`) | `LLM_TIMEOUT_SECONDS` 120; 1 retry on a timeout or connection error; invalid output gets 1 retry (vision reader, Mode A, the Coordinator's final answer) |
| LLM availability check | 5 s (`/api/tags`) |
| Kev requests (`kev.ask`) | `KEV_TIMEOUT_SECONDS` 60; 1 retry on a timeout or connection error; `/health` 3 s |
| Assistant | 6 tool calls per question; A-tools Coordinator 8 |
| `query_data` | 200 rows, 5 s per query (read-only connection) |
| External actions | `RECEIVER_MAX_ATTEMPTS` 3, delay `RECEIVER_RETRY_DELAY_SECONDS` 2 s doubling; lookup before any retry of an unconfirmed send |
| Events | A claimed event stuck in `processing` is reclaimed after `EVENT_CLAIM_TIMEOUT_MINUTES` 15 |
| Worker start | 10 connection attempts, 1 s apart (Windows releases a killed process's file handles about a second later) |
| SQLite | 30 s busy timeout |
| Review and approvals | `REVIEW_DEADLINE_HOURS` 48 (then escalated), `APPROVAL_EXPIRY_HOURS` 72 (then never executed), `DUE_SOON_HOURS` 4 |
| Interrupted runs | `INTERRUPTED_AFTER_MINUTES` 15 without activity |

**Implemented behavior when a dependency is unavailable:**
- **School LLM server down:** the workflow still runs. Only the vision fallback is skipped (an
  unreadable field stays `needs_review` for the officer), the chat assistant is unavailable, and
  the shadow mode records an LLM error. Tested in G1 and the Milestone 2 cases.
- **Kev down:** no recommendation and no Qwen backup. The case is saved with its calculations,
  rules and score, recommended `refer`, and marked `KEV_UNAVAILABLE`; the queue orders by rules.
  Tested in the "Kev stopped" case: the officer's approval still executed once.
- **Receiver down or failing:** retries with the same idempotency key and a growing delay, then
  `failed` and an escalation to the senior officer, who can retry. A lost confirmation is
  resolved by lookup. Tested in Part E and the lost-confirmation case.
- **Worker killed:** the event is reclaimed and the workflow resumes from the first missing step.
  An action left in `sending` is looked up before any retry. Tested in the interrupted and
  lost-confirmation cases.
- **Phoenix down:** tracing errors are swallowed; spans are dropped.

## Operational records

What is recorded to reconstruct a run and detect problems, all in `loans.db`:

| Record | Where |
|---|---|
| Run id (one per workflow run; on every row the run creates) | `run_id` columns, `applications.current_run_id` |
| State transitions (from → to, with the event and actor; rejected ones too) | `audit_log` step `state` |
| Events (source id, type, payload, status, attempts, duplicates, error) | `events` |
| Reviewer decisions and roles | `officer_reviews`, `audit_log` (`human:<name>`), "opened case" rows |
| Approvals (action, target, content hash, who, role, expiry, used or expired) | `approvals` |
| Outbox actions and confirmations (idempotency key, attempts, lookups, status) | `outbox`, `audit_log` step `outbox`, `receiver_confirmation` events |
| Outcome | `applications.status`, `recommendations` (official and shadow) |
| Model and snapshot versions | `risk_scores.model_version`, `snapshots.hash`, `recommendations.snapshot_hash`, `kev_judgments.snapshot_hash` |
| Token counts and durations | `audit_log` details of every LLM and Kev call (`input_tokens`, `output_tokens`, `images`, `duration_seconds`, `attempt`) |
| Step timing | `audit_log` `step finished` rows (start, end, duration) |
| Trace id (when tracing is on) | `audit_log.trace_id`, matching Phoenix |
| Process starts | "worker started", "dashboard started" rows |

The Operations page reads these to show the monitor, the errors and the run timeline.

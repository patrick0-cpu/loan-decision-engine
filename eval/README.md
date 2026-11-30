# Evaluation

Every script here works on a **copy** of `loans.db` (and, where it sends anything, a fresh
`receiver.db`), so the real databases never receive test rows.

| Script | What it measures | Writes (in `results/<date>/`) |
|---|---|---|
| `run_m3_cases.py` | The nine Milestone 3 cases with real worker processes (`--only "Case name"`, `--keep` to keep the copies) | `m3_cases.md`, `.json`; timeline images in `docs/` |
| `speed_test.py` | Kev vs Qwen on the decision step, same 20 snapshots | `speed_test.md`, `.json` |
| `compare_m3.py` | Extraction methods on all 50 documents; decision modes A, B and A-tools on 20 snapshots (`--only extraction` or `decision`) | `compare_m3.md`, `.json`, `explanations_blind.csv`, `explanations_key.json` |
| `run_query_eval.py` | `query_data` on `query_questions.json` (20 questions, reference SQL) | `query_eval.md`, `.json` |
| `cost_model.py` | Measured quantities and the cost model, priced from `prices/prices_<date>.json` | `cost_model.md`, `.json` |
| `run_cases.py` | The Milestone 2 cases (below) and the model comparison | `cases.md`, `compare.md` |

`run_cases.py` runs the workflow on test inputs and records expected versus actual behaviour.
It always works on a **copy** of `loans.db` (made with SQLite's backup API; the real file is
only read) and a temporary uploads folder, both deleted afterwards, so the real database never
receives test rows.

## Before you run it

```powershell
# samples/ is committed (S01 to S25, answer_key.json, answer_key_new.json)
python scripts/train_ebm.py --target-means default     # a trained model in models/
```

The LLM cases also need the school server settings in `.env` (see the main README).

## The six cases

```powershell
python eval/run_cases.py                    # uses LLM_MODEL_ACTIVE
python eval/run_cases.py --model qwen3.5:35b
```

| Case | Requirement |
|---|---|
| Clean sample, then a scripted officer approval | 1. Representative successful case |
| Planted income mismatch | 2. Different input condition / branch |
| Text file renamed to `.pdf` | 3. Invalid or failing case |
| Missing bank statement | Extra: failing case |
| Kev and the LLM unavailable | Extra: fallback path (refer, `KEV_UNAVAILABLE`) |
| Interrupted inside the risk score step, then resumed | Extra: recovery path |

If the LLM server can't be reached, the first two cases are recorded as "not run" and the
others still run.

## Comparing two models

```powershell
python eval/run_cases.py --compare qwen3.5:latest,qwen3.5:35b --samples all
python eval/run_cases.py --compare qwen3.5:latest,qwen3.5:35b --samples S01,S04,S10
```

List the smaller model first. The script applies the team's decision rule (E10):
use the smaller model if it is within 5 points on extraction accuracy, catches at least as many
planted mismatches, and its validation pass rate is not more than 5 points lower. Running all
20 samples with two models takes roughly an hour.

## Results

Each run writes `eval/results/<YYYY-MM-DD>/`: `cases.md` and `cases.json`, or `compare.md`
and `compare.json`. The results hold only the fictional sample applicants, so they can be
committed. Interpretations in `cases.md` are drafts for the team to review.

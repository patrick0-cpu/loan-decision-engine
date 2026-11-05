# Phase 3 comparisons (2026-11-04)

LLM: `qwen3.5:35b`; Kev: Kev 4B (local).

## 1. Extraction: text and OCR vs Qwen vision

| Method | Documents | Fields correct | Median s per document | Slowest s |
|---|---|---|---|---|
| Text layer (PDFs) | 48 | 240/240 | 0.013 | 0.085 |
| OCR (every document) | 50 | 250/250 | 2.005 | 4.587 |
| Qwen vision (every field) | 50 | 250/250 | 3.433 | 4.168 |
| The chain as run (hybrid) | 50 | 250/250 | | |

Documents needing the officer: 0/50 with the chain alone (`no_llm`), 0/50 with the vision fallback (`hybrid`).

## 2. Decision modes on the same 20 snapshots

| Mode | Answers | Validation passed | Planted mismatches not approved | Median s | Slowest s | Calls | Input tokens | Output tokens | approve / deny / refer |
|---|---|---|---|---|---|---|---|---|---|
| B: Kev 4B | 20/20 | 20/20 | 5/5 | 2.88 | 3.35 | 20 | 86919 | 0 | 7 / 12 / 1 |
| A: Qwen, case summary | 20/20 | 20/20 | 5/5 | 39.16 | 53.75 | 20 | 118255 | 3826 | 4 / 9 / 7 |
| A-tools: Coordinator (evaluation only) | 20/20 | 16/20 | 5/5 | 11.18 | 17.07 | 60 | 131008 | 12271 | 3 / 6 / 11 |

Agreement: B vs A 14/20; B vs A-tools 10/20; A vs A-tools 14/20.

Kev reports input tokens only (its output is scores, 0 tokens). Explanations for blind rating: `explanations_blind.csv` (key in `explanations_key.json`).

| Sample | Planted | B | A | A-tools |
|---|---|---|---|---|
| S01 | yes | deny | refer | refer |
| S02 |  | deny | refer | refer |
| S03 |  | deny | deny | deny |
| S04 | yes | deny | deny | deny |
| S05 |  | approve | approve | approve |
| S06 |  | approve | approve | refer |
| S07 |  | refer | refer | refer |
| S08 | yes | deny | refer | refer |
| S09 | yes | deny | deny | refer |
| S10 |  | approve | approve | refer |
| S11 |  | deny | deny | refer |
| S12 |  | deny | deny | deny |
| S13 |  | approve | refer | refer |
| S14 |  | deny | deny | deny |
| S15 |  | deny | deny | refer |
| S16 |  | approve | refer | refer |
| S17 | yes | deny | deny | deny |
| S18 |  | approve | approve | approve |
| S19 |  | approve | refer | approve |
| S20 |  | deny | deny | deny |

### Why 4 A-tools answers failed validation

Rerun on 2026-11-04 (Phase 3 additions, item 8): A-tools on the same 4 snapshots, on a database copy built as for K2 (snapshot hashes identical: S02 `ae1d95f26291`, S06 `d696d2f7c9cd`, S12 `27f1e850ce2c`, S20 `76c5e2381f5b`), kept until the reasons were read.

| Sample | K2 | Rerun | Failure |
|---|---|---|---|
| S02 | refer, failed | refer, failed | `NUMBER: explanation states numbers no tool returned: 0.5` |
| S06 | refer, failed | refer, passed | K2's explanation (E019 in `explanations_blind.csv`), validated again against the same snapshot: `0.5` unsupported. The rerun's explanation didn't cite the threshold, so it passed |
| S12 | deny, failed | deny, failed | `NUMBER: explanation states numbers no tool returned: 0.5` |
| S20 | deny, failed | refer, failed | `NUMBER: explanation states numbers no tool returned: 0.5` |

Each failing explanation says the default probability is above or below "the approval threshold of 0.5". The threshold is real (`validation.HIGH_RISK`), and A-tools knows it from its system prompt, but no tool returns it: the A-tools tools read only the snapshot, and the snapshot holds no policy threshold. So the number check is right to reject it as untraceable. The other 4 A-tools explanations that cite 0.5 (S03, S05, S07, S19) passed only because an unrelated snapshot value rounds to 0.5 at one decimal (0.5429, 0.5429, 0.4757, 0.498), a limit of matching numbers by value. No reason-code or consistency failure occurred. Each rerun call took 200 to 370 s (the school server answered thinking calls slowly that day; K2's median was 11 s).

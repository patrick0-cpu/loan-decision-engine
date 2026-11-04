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

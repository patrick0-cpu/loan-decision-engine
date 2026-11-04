# Speed test: Kev vs Qwen, decision step only (2026-11-04)

Same 20 snapshots; one untimed warm-up call per model first.

| Mode | Model | Median s per application | Slowest s | Calls |
|---|---|---|---|---|
| B (Kev, Q1 to Q3 in one request) | ggml-org/Kev-4B-GGUF:Q8_0 | 2.888 | 3.32 | 20 |
| A (Qwen, one call on the case summary) | qwen3.5:35b | 43.431 | 76.456 | 20 |

H5 priority scoring (Kev, 2 questions) per case: median 2.455 s, slowest 2.517 s.

**Kev is faster: median 2.89 s vs 43.43 s per application, 15.0 times faster.**

Recommendations agree on 14/20 snapshots.

| Sample | Kev s | Kev rec | Qwen s | Qwen calls | Qwen rec | Priority s |
|---|---|---|---|---|---|---|
| S01 | 2.897 | deny | 34.351 | 1 | refer | 2.409 |
| S02 | 2.905 | deny | 45.759 | 1 | refer | 2.464 |
| S03 | 2.902 | deny | 47.573 | 1 | deny | 2.469 |
| S04 | 3.32 | deny | 32.09 | 1 | deny | 2.47 |
| S05 | 2.798 | approve | 53.699 | 1 | approve | 2.429 |
| S06 | 2.858 | approve | 42.204 | 1 | approve | 2.461 |
| S07 | 2.863 | refer | 46.318 | 1 | refer | 2.517 |
| S08 | 2.958 | deny | 44.659 | 1 | refer | 2.432 |
| S09 | 3.237 | deny | 63.734 | 1 | deny | 2.469 |
| S10 | 3.233 | approve | 40.633 | 1 | approve | 2.461 |
| S11 | 2.851 | deny | 24.353 | 1 | deny | 2.439 |
| S12 | 2.88 | deny | 76.456 | 1 | deny | 2.46 |
| S13 | 2.735 | approve | 46.972 | 1 | refer | 2.39 |
| S14 | 2.915 | deny | 37.184 | 1 | deny | 2.458 |
| S15 | 2.845 | deny | 27.034 | 1 | deny | 2.44 |
| S16 | 2.864 | approve | 29.63 | 1 | refer | 2.449 |
| S17 | 3.281 | deny | 68.892 | 1 | deny | 2.475 |
| S18 | 2.85 | approve | 45.521 | 1 | approve | 2.452 |
| S19 | 2.847 | approve | 33.873 | 1 | refer | 2.448 |
| S20 | 2.942 | deny | 38.05 | 1 | deny | 2.434 |

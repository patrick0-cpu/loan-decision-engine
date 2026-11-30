# Model benchmarks

This documents the chat models on the school server. It changes no model choice: `qwen3.5:35b`
stays the default chat model and the vision fallback, and Kev 4B stays the decision model.

## Published score against cost

![Artificial Analysis Intelligence Index against the lowest OpenRouter price](benchmarks.png)

**Score:** the Artificial Analysis Intelligence Index, as written in the article "Sub-32B Open
Weights" (https://artificialanalysis.ai/articles/sub-32b-open-weights, dated 2026-04-13, looked up
2026-11-30). It is the one public source found that states a score for more than one of these
models on the same index; the article names no index version, and two of its three scores are
written as approximate ("~24"). **Cost (x axis):** the average of the lowest listed input price
and the lowest listed output price per million tokens among the providers OpenRouter lists for the
same model (https://openrouter.ai/api/v1/models/<id>/endpoints, looked up 2026-11-30; the
figures are in `eval/prices/openrouter_chat_models_2026-11-30.json`).

| Model here | Size (school server) | Score | Score as published | OpenRouter model | Lowest input / output (USD per M) | x |
|---|---|---|---|---|---|---|
| `qwen3.5:35b` | 36.0B MoE, Q4_K_M | 37 | Qwen3.5 35B A3B (Reasoning): 37 | `qwen/qwen3.5-35b-a3b` (7 providers) | 0.065 / 0.75 | 0.4075 |
| `gpt-oss:20b` | 20.9B, MXFP4 | ~24 | gpt-oss-20B (high): "~24" | `openai/gpt-oss-20b` (11 providers) | 0.017 / 0.085 | 0.051 |
| `nemotron-3-nano:latest` | 31.6B MoE, Q4_K_M | ~24 | NVIDIA Nemotron 3 Nano 30B A3B (Reasoning): "~24" | `nvidia/nemotron-3-nano-30b-a3b` (1 provider) | 0.06 / 0.24 | 0.15 |

**Not plotted** (no score from that source, or no OpenRouter listing of the same model):

| Model here | Size | Published score | OpenRouter price (lowest input / output) |
|---|---|---|---|
| `gpt-oss:120b` | 116.8B | not in that source | `openai/gpt-oss-120b`: 0.03 / 0.15 |
| `gpt-oss-safeguard:latest` | 20.9B | not in that source | `openai/gpt-oss-safeguard-20b`: 0.07 / 0.20 |
| `gemma3:27b` | 27.0B | not in that source (it gives "Gemma 3: 10" with no size) | `google/gemma-3-27b-it`: 0.064 / 0.128 |
| `gemma3:latest` | 4.3B | not in that source | `google/gemma-3-4b-it`: 0.04 / 0.05 |
| `llama3.1:latest` | 8.0B | not in that source | `meta-llama/llama-3.1-8b-instruct`: 0.02 / 0.04 |
| `qwen3.5:latest` | 9.7B | not in that source | `qwen/qwen3.5-9b`: 0.0425 / 0.0625 |
| `qwq:32b` | (the server answers 403 to `/api/show`) | not in that source | no listing found |
| `qwen2.5:32b` | 32.8B | not in that source | no listing of the 32B instruct model (only the coder and 72B models) |
| `devstral:latest` | 23.6B | not in that source | no listing of Devstral Small |
| `devstral-small-2:latest` | 24.0B | not in that source | no listing of Devstral Small 2 |
| `phi4-mini:latest` | 3.8B | not in that source | no listing (only Phi-4, 14B) |
| `qwen2.5:1.5b` | 1.5B | not in that source | no listing |
| `smollm2:1.7b` | 1.7B | not in that source | no listing |

Other sources were checked and not used: the Artificial Analysis leaderboard page
(https://artificialanalysis.ai/leaderboards/models, read 2026-11-30) showed no score for most of
these models; the Arena text leaderboard (https://arena.ai/leaderboard/text, updated 2026-11-22,
427 models) lists 8 of them by rank but shows scores only for its top 15, and a rank is not a
score. Sizes come from the school server's `/api/show` (`parameter_size`, quantization).

## Latency on the school server

Time to first token (TTFB) and load time in seconds. Tests 1 and 2 are the user's measurements
(cold: the model not loaded; warm: the next call). "not measured": the measurement script failed
on that value (a `jq`/`awk` parse error). `qwq:32b` returned in about 0.01 s with the same parse
error, which suggests an error reply rather than an answer, so its row is not counted.

| Model | Test 1 cold | Test 1 warm | Test 1 load | Test 2 cold | Test 2 warm | Test 2 load |
|---|---|---|---|---|---|---|
| gemma3:27b | 32.545 | 5.191 | 0.92 | 9.707 | 2.338 | 1.09 |
| qwq:32b | not measured | not measured | not measured | not measured | not measured | not measured |
| qwen2.5:32b | 21.512 | 7.122 | 0.39 | 7.874 | 1.458 | 0.58 |
| smollm2:1.7b | 10.550 | 0.571 | 0.24 | 1.390 | 0.278 | 0.21 |
| phi4-mini:latest | 15.361 | 0.679 | 0.44 | 2.443 | 0.696 | 0.60 |
| nemotron-3-nano:latest | 21.801 | 8.070 | 0.50 | 19.857 | 3.211 | 0.58 |
| devstral:latest | 27.637 | 1.413 | 0.46 | 7.447 | 0.901 | 0.62 |
| devstral-small-2:latest | 27.776 | 2.239 | 0.40 | 4.754 | 0.897 | 0.63 |
| qwen3.5:35b | 48.294 | 18.395 | 0.64 | 12.997 | 4.137 | 0.79 |
| qwen3.5:latest | 29.473 | 42.250 | 0.78 | 7.722 | 4.756 | 0.78 |
| qwen2.5:1.5b | 13.416 | 1.777 | 0.45 | 1.792 | 0.589 | 0.52 |
| gpt-oss:120b | 61.368 | 4.263 | 0.81 | 36.769 | 8.650 | 0.98 |
| gpt-oss:20b | 14.854 | 2.494 | 0.85 | 7.992 | 1.207 | 0.82 |
| gpt-oss-safeguard:latest | 21.744 | 4.990 | 0.80 | 5.961 | 1.412 | 0.84 |
| gemma3:latest | 19.450 | 2.176 | 0.91 | 4.013 | 1.359 | 0.89 |
| llama3.1:latest | 15.778 | 1.252 | 0.46 | 7.890 | 0.806 | 0.58 |
| mxbai-embed-large:latest | embedding model | | | | | |
| embeddinggemma:latest | embedding model | | | | | |
| nomic-embed-text-v2-moe:latest | embedding model | | | | | |
| nomic-embed-text:latest | embedding model | | | | | |

**This project's measurements of `qwen3.5:35b`** (`eval/latency.py`, the same method: one streamed
chat request, TTFB to the first text chunk, the server's `load_duration`; 2026-11-30, the model
not loaded at the start of each run; results in `eval/results/2026-11-30/latency_*.json`):

| Run | Cold TTFB | Load | Warm TTFB | Model expires after |
|---|---|---|---|---|
| Before (no `keep_alive` sent) | 7.83 | 7.70 | 0.78 | 30 min (the server's default) |
| After (`keep_alive=10m`) | 7.73 | 7.60 | 0.87 | 10 min |
| After, with run.py's startup warm-up | (warm-up 9.08 s, in the background) | | 0.85 (first request 1.01) | 10 min |

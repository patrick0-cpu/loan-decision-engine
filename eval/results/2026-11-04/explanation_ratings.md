# Explanation ratings (K2 explanations, S01 to S20)

Rated blind by a panel of three outside AIs from the case summaries, told to ignore format and writing style. Each rater scored the 60 explanations of `explanations_blind.csv` (20 per mode, shuffled, no mode labels) for clarity, accuracy and usefulness from 1 to 5, using the case summaries in `case_summaries/` (snapshot hashes identical to K2's). The raters were also told not to count the system's own confidence scores as errors. Their files are in `ratings/`; this report joins them with `explanations_key.json` after rating. `explanations_blind.csv` itself stays unscored.

Checks before combining: the three files have the same 60 ids, samples and explanation texts as `explanations_blind.csv`, and no blank score.

## Panel result

Mean of the three raters (60 scores per cell: 20 rows × 3 raters), with each rater's own mean (20 rows) in brackets as rater 1 / 2 / 3.

| Mode | Rows | Clarity | Accuracy | Usefulness | K2 validation passed (code) |
|---|---|---|---|---|---|
| Kev (Mode B) | 20 | 4.98 (4.95 / 5 / 5) | 5 (5 / 5 / 5) | 4 (4.4 / 3.75 / 3.85) | 20/20 |
| Mode A (Qwen, case summary) | 20 | 4.12 (3.75 / 3.85 / 4.75) | 5 (5 / 5 / 5) | 3.95 (4.2 / 3.4 / 4.25) | 20/20 |
| A-tools (evaluation only) | 20 | 3.93 (3.55 / 3.6 / 4.65) | 4.68 (4.2 / 4.9 / 4.95) | 4.72 (4.9 / 4.5 / 4.75) | 16/20 |

K2's validation pass rate is the code-measured check: every number in the explanation must come from the snapshot, every reason code must be allowed, and the recommendation must agree with the rules (`validation.py`). The panel's accuracy score is a separate, human-style reading of the same explanations against the case summary.

## The 0.5 threshold disagreement

8 explanations (E019, E023, E030, E039, E040, E051, E054, E059) say the default probability is above or below "the 0.5 threshold for approval". All 8 are from A-tools. Rater 1 scored their accuracy 3 ("not in case"); raters 2 and 3 scored 5.

**Raters 2 and 3 were right** that the statement is true. The threshold is part of the decision code: `validation.py` sets `HIGH_RISK = 0.5` ("no approve at or above this default probability"), and output validation rejects an approve at or above it, for every mode. A-tools learns it from its system prompt ("Recommend approve only if there are no critical flags and the default probability is below 0.5", `coordinator.py`). Each of the 8 states the comparison in the right direction (table below). Rater 1 was right that the case summary doesn't print it: neither the snapshot nor the A-tools tools (which read only the snapshot) return 0.5, so a rater working from the summary couldn't confirm it.

The same fact explains the 4 A-tools answers that failed K2's validation (item 8 of the Phase 3 additions, `compare_m3.md`): S02, S06, S12 and S20 failed with `NUMBER: explanation states numbers no tool returned: 0.5`. The other 4 that cite 0.5 (S03, S05, S07, S19) passed only because an unrelated snapshot value rounds to 0.5 at one decimal (0.5429, 0.5429, 0.4757 and 0.498): the number check matched the right digits from the wrong source.

| Row | Sample | Default probability | Statement |
|---|---|---|---|
| E019 | S06 | 2.4% | The model's default probability is 0.0238 which is well below the approval threshold of 0.5 with strong protective factors including person_income at -1.396 and loan_percent_income at -0.8723. |
| E023 | S19 | 11.8% | The model's default probability is 0.1178, well below the 0.5 threshold for approval. |
| E030 | S03 | 93.8% | The application has a default probability of 0.9381, which exceeds the approval threshold of 0.5. |
| E039 | S20 | 77.0% | The application has a default probability of 0.7702, which exceeds the approval threshold of 0.5. |
| E040 | S02 | 63.4% | The application has a default probability of 0.6342, which exceeds the approval threshold of 0.5. |
| E051 | S12 | 99.3% | The application has a default probability of 0.9932, which is significantly above the approval threshold of 0.5. |
| E054 | S05 | 22.9% | The application has no critical flags from rule checks or consistency checks, and the model's default probability is 0.2294 which is below the 0.5 threshold for approval. |
| E059 | S07 | 38.6% | The application has no critical rule flags or consistency check failures and a default probability of 0.3864 below the 0.5 threshold for approval. |

Panel means with rater 1's 8 accuracy scores set to the correct raters' value (5):

| Mode | Accuracy as rated | Accuracy corrected | Clarity | Usefulness |
|---|---|---|---|---|
| Kev (Mode B) | 5 | 5 | 4.98 | 4 |
| Mode A (Qwen, case summary) | 5 | 5 | 4.12 | 3.95 |
| A-tools (evaluation only) | 4.68 | 4.95 | 3.93 | 4.72 |

The rater files are unchanged; the correction is applied only in this table.

## Agreement between raters

Rows (out of 60) where two raters gave the same score, and within 1 point.

| Score | Raters 1 and 2 | Raters 1 and 3 | Raters 2 and 3 |
|---|---|---|---|
| clarity | 56 same, 60 within 1 | 22 same, 55 within 1 | 24 same, 57 within 1 |
| accuracy | 51 same, 51 within 1 | 51 same, 52 within 1 | 59 same, 60 within 1 |
| usefulness | 25 same, 58 within 1 | 40 same, 59 within 1 | 34 same, 58 within 1 |

Rows where a pair agrees on all three scores: raters 1 and 2: 18/60; raters 1 and 3: 11/60; raters 2 and 3: 18/60.

No pair agrees exactly on almost every row (highest: 18/60 on all three scores), so there is no sign that two raters are the same model. Two single scores come close: raters 2 and 3 give the same accuracy on 59 of 60 rows, but almost every accuracy score is 5 (little to disagree on); raters 1 and 2 give the same clarity on 56 of 60. Their other scores and their notes differ, so the agreement reads as two raters reaching the same judgment, not as one model twice.

## Kev by recommendation

Kev's mean usefulness by its recommendation, per rater.

| Kev recommended | Rows | Rater 1 | Rater 2 | Rater 3 | Panel |
|---|---|---|---|---|---|
| approve | 7 | 4 | 2.86 | 3 | 3.29 |
| deny | 12 | 4.67 | 4.42 | 4.5 | 4.53 |
| refer | 1 | 4 | 2 | 2 | 2.67 |

**Finding.** Kev's explanation lists the model's drivers only in the sentence "Principal reasons if the decision is adverse" (`decision.explain_kev`), which prints the applicable reasons Kev scores 0.5 or more. 9 of Kev's 20 explanations have no such sentence (approve 7, deny 1, refer 1), so they name no risk driver or protective factor at all. Rater notes mention missing drivers on 12 Kev rows: E006 (deny), E012 (approve), E016 (deny), E017 (deny), E031 (approve), E034 (approve), E037 (approve), E038 (refer), E041 (approve), E043 (approve), E049 (approve), E055 (deny). The approve and refer explanations are hit hardest, as the table shows.

## Lowest-scored rows per mode

The 3 rows per mode with the lowest total (3 scores × 3 raters, out of 45), with the raters' notes.

### Kev (Mode B)

| Row | Sample | Recommendation | Total | Notes (rater 1 / 2 / 3) |
|---|---|---|---|---|
| E006 | S02 | deny | 38 | misses main risk drivers (interest rate +2.234, loan purpose); no reasons for 63.4% PD / misses the main risk drivers: interest rate, loan purpose, and loan amount / omits the main risk drivers: interest rate and loan purpose |
| E038 | S07 | refer | 38 | — / provides probability and no flags but omits the main risk drivers and protective factors / misses the main risk drivers: loan purpose and interest rate |
| E031 | S05 | approve | 39 | — / gives the probability and no flags but misses the main risk drivers and protective factors / omits the main risk drivers and protective factors |

### Mode A (Qwen, case summary)

| Row | Sample | Recommendation | Total | Notes (rater 1 / 2 / 3) |
|---|---|---|---|---|
| E010 | S02 | refer | 36 | misses main risk drivers (interest rate +2.234, loan purpose) / misses the main risk drivers: interest rate, loan purpose, and loan amount / omits the main risk drivers: interest rate, loan purpose and loan amount |
| E021 | S04 | deny | 36 | no explicit recommendation (deny not stated) / recommendation is not explicit; misses PAY_FREQUENCY_INCONSISTENT and the main model risk drivers / misses PAY_FREQUENCY_INCONSISTENT warning |
| E014 | S07 | refer | 37 | — / misses the main risk drivers, especially loan purpose and interest rate / omits the main risk drivers: loan purpose and interest rate |

### A-tools (evaluation only)

| Row | Sample | Recommendation | Total | Notes (rater 1 / 2 / 3) |
|---|---|---|---|---|
| E054 | S05 | approve | 36 | no explicit recommendation; states 0.5 approval threshold, not in case / recommendation is only implied rather than stated explicitly / — |
| E023 | S19 | approve | 37 | no explicit recommendation; states 0.5 approval threshold, not in case / recommendation is only implied rather than stated explicitly / does not mention home ownership and loan amount as risk drivers |
| E039 | S20 | deny | 37 | no explicit recommendation; states 0.5 approval threshold, not in case / recommendation is only implied rather than stated explicitly / omits home ownership and loan amount as risk drivers |

## Prose explanations and the recommendation

Rater notes say the recommendation isn't stated in the text on 14 of the 40 prose explanations (Mode A 5, A-tools 9), which lowered their clarity. Mean clarity of these rows: 3.52; other prose rows: 4.29. Page 4 shows the recommendation separately, above the explanation, so an officer always sees it; the raters saw the explanation text alone.

## Validation and the template

- K2's validation pass rate: Kev 20/20, Mode A 20/20, A-tools 16/20 (`compare_m3.md`). The 4 A-tools answers that failed validation (S02, S06, S12, S20) all failed the number check on "0.5", the approval threshold from A-tools' prompt, which no tool returns (see "The 0.5 threshold disagreement" above, and `compare_m3.md`). So the code-measured check and the panel disagree on these rows: the statement is true of the system, but it isn't traceable to the snapshot, which is what the check requires.
- Kev's explanation is a template filled by code from the snapshot and Kev's scores (`decision.explain_kev`): every number is copied from the snapshot or from Kev's answer, so it can't misstate a fact. Its high accuracy is a property of the design, reported here as a result. Its fixed format can also be recognized by a rater, so the rating isn't fully blind for Kev; accuracy and usefulness were scored against the case summary, not on style.


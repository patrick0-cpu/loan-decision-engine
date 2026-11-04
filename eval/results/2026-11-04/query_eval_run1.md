# query_data accuracy (2026-11-04, qwen3.5:35b)

**18 of 20 correct.** A question is correct when the rows its query_data call returned equal the expected rows from the question's SQL.

| Id | Question | Read as | Result | Seconds |
|---|---|---|---|---|
| Q01 | How many loans are in the historical data? | number of rows in historical_loans | pass | 4.1 |
| Q02 | What is the overall default rate in the historical loans? | default rate in historical_loans | pass | 4.8 |
| Q03 | Show the default rate by loan purpose. | default rate in historical_loans by loan_intent | pass | 4.3 |
| Q04 | What is the default rate for each home ownership type? | default rate in historical_loans by home_ownership | pass | 4.6 |
| Q05 | How many historical loans are there per education level? | number of rows in historical_loans by education | pass | 4.9 |
| Q06 | What is the average loan amount for each loan purpose? | average loan_amnt in historical_loans by loan_intent | pass | 4.7 |
| Q07 | What is the average interest rate of the historical loans that defaulted? | average loan_int_rate in historical_loans, where loan_status eq 1 | pass | 4.3 |
| Q08 | What is the default rate of borrowers with a previous default on file? | default rate in historical_loans, where previous_default_on_file eq True | FAIL | 8.1 |
| Q09 | How many historical loans have a credit score below 500? | number of rows in historical_loans, where credit_score lt 500 | pass | 4.0 |
| Q10 | Show the default rate by credit score band. | default rate in historical_loans by credit_score_band | pass | 4.9 |
| Q11 | What is the largest loan amount in the historical data? | highest loan_amnt in historical_loans | pass | 4.1 |
| Q12 | What share of historical loans falls in each home ownership type? | share of rows in historical_loans by home_ownership | pass | 4.2 |
| Q13 | How many historical borrowers are there by gender? | number of rows in historical_loans by gender | pass | 3.8 |
| Q14 | What is the default rate by age band? | default rate in historical_loans by age_band | pass | 6.9 |
| Q15 | How many applications are in the system, by status? | number of rows in applications by status | pass | 3.5 |
| Q16 | How many recommendations of each kind (approve, deny, refer) have been made? | number of rows in recommendations by recommendation | pass | 5.4 |
| Q17 | How many flags of each code have been raised? | number of rows in flags by code | pass | 4.3 |
| Q18 | What is the average stored default probability across the risk scores? | average default_probability in risk_scores | pass | 4.3 |
| Q19 | How many audit log entries are there per actor? | number of rows in audit_log by actor | pass | 3.9 |
| Q20 | What is the default rate of venture loans with an interest rate above 15%? | default rate in historical_loans, where loan_intent eq venture and loan_int_rate gt 15 | FAIL | 7.0 |

## Failures

### Q08: What is the default rate of borrowers with a previous default on file?
- Spec: `{"source": "historical_loans", "metric": "default_rate", "metric_column": null, "group_by": [], "filters": [{"column": "previous_default_on_file", "op": "eq", "value": true}], "chart": "none"}`
- Expected: {'(all)': 0.0}
- Got: {'(all)': 'None'}
- Answer: Based on the query results, **no borrowers** in the historical loans dataset were found with a `previous_default_on_file` value of `true`. The default rate calculation returned 0 matching records (n=0).

This could mean either:
- No borrowers have this flag set to true in the current data
- The field might use different values (like "Yes"/"No") instead of boolean true/false

Would you like me to c
- Error: None

### Q20: What is the default rate of venture loans with an interest rate above 15%?
- Spec: `{"source": "historical_loans", "metric": "default_rate", "metric_column": null, "group_by": [], "filters": [{"column": "loan_intent", "op": "eq", "value": "venture"}, {"column": "loan_int_rate", "op": "gt", "value": 15}], "chart": "none"}`
- Expected: {'(all)': 0.4187}
- Got: {'(all)': 'None'}
- Answer: Based on the historical loan data, there were **no venture loans** recorded with an interest rate above 15%, so a default rate cannot be calculated for that specific group.
- Error: None


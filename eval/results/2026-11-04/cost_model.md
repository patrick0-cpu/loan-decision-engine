# Measured quantities and cost model (2026-11-04)

10 sample applications through the inbox, the worker (Kev official, hybrid extraction), a scripted officer approval on page 4, and the outbox; 10 completed. The first 5 also ran Qwen Mode A as the shadow mode.

## Model operations per application

| Operation | Calls | Input tokens | Output tokens | Images | Retries | Seconds | Price range (USD) |
|---|---|---|---|---|---|---|---|
| kev decision (Mode B) | 1.0 | 4503.7 | 0.0 | 0.0 | 0.0 | 2.94 | 0.000189 to 0.000189 |
| kev queue priority | 1.0 | 617.1 | 0.0 | 0.0 | 0.0 | 2.4 | 0.000026 to 0.000026 |
| qwen Mode A (shadow, per shadowed application) | 1.0 | 6399.6 | 205.6 | 0 | 0.0 | 42.35 | 0.000570 to 0.001906 |
| chat assistant (per question) | 2.3 | 4475.3 | 420.3 | 0 | | | 0.000606 to 0.001831 |

**Official model operations per completed application: $0.000215 to $0.000215** at the published OpenRouter provider prices. Monthly:

- 3,750 applications (team assumption (45,000 loans as one year)): $0.81 to $0.81
- 1,875 applications (half): $0.40 to $0.40
- 7,500 applications (double): $1.61 to $1.61

## Other measured quantities

- Processing time (submitted to recommendation ready): median 20.676 s, slowest 56.263425 s (target under 120 s: met).
- Full case (submitted to decision carried out) in this test: median 80.591 s (target within 48 h: met; the officer was scripted, so this excludes real waiting time).
- Officer review time (opened case to decision, scripted officer, a **test measurement, not a production figure**): median 3.982 s, priced at the BLS median $36.87/h (May 2025): $0.0408.
- Storage per application: 38,912 bytes of database and 4,019 bytes of uploaded documents; rows: applications 1.0, documents 2.0, extracted_fields 12.0, calculations 3.0, flags 1.5, risk_scores 1.0, snapshots 1.0, recommendations 1.5, kev_judgments 11.1, officer_reviews 1.4, approvals 2.0, outbox 2.0, events 4.4, audit_log 47.5.
- External actions per application: book_loan 1.0, send_notice 1.0.
- Median seconds per step: document_reader 0.14, calculations 0.01, rule_check 0.0, consistency_check 0.0, risk_score 0.01, snapshot 0.01, decision 19.2, gatekeeper 0.01.

Prices: `eval\prices\prices_2026-11-04.json` (sources and dates inside).

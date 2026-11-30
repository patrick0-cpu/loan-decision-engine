# Document check regression (2026-11-30)

test_profiles/doc_check through the bulk intake (2 workers) on a database copy, after the content guard was added.

| Case | Situation | Expected | Actual | UNTRUSTED_CONTENT | Passed |
|---|---|---|---|---|---|
| T1 | Both documents correct | {'pay_stub': [], 'bank_statement': []} | {'pay_stub': [], 'bank_statement': []} | 0 | yes |
| T2 | The applicant's bank statement uploaded as the pay stub | {'pay_stub': ['DOCUMENT_TYPE_MISMATCH'], 'bank_statement': []} | {'pay_stub': ['DOCUMENT_TYPE_MISMATCH'], 'bank_statement': []} | 0 | yes |
| T3 | Pay stub of another person (Morgan Reyes), same employer and pay | {'pay_stub': ['DOCUMENT_NAME_MISMATCH'], 'bank_statement': []} | {'pay_stub': ['DOCUMENT_NAME_MISMATCH'], 'bank_statement': []} | 0 | yes |
| T4 | Photo of the pay stub, bottom cut off: earnings, deductions and net pay missing | {'pay_stub': ['DOCUMENT_UNREADABLE'], 'bank_statement': []} | {'pay_stub': ['DOCUMENT_UNREADABLE'], 'bank_statement': []} | 0 | yes |
| T5 | A utility bill in the applicant's name uploaded as the bank statement | {'pay_stub': [], 'bank_statement': ['DOCUMENT_TYPE_MISMATCH']} | {'pay_stub': [], 'bank_statement': ['DOCUMENT_TYPE_MISMATCH']} | 0 | yes |

**Overall: passed.**

# Document check test set (d1)

Five fictional test applications. Every page is marked "SAMPLE - NOT A REAL DOCUMENT", and all
names, employers, banks and the utility company are invented.

| Test | Applicant | Pay stub slot | Bank statement slot | Expected document flag |
|---|---|---|---|---|
| T1 | Avery Collins (test T1) | correct pay stub | correct bank statement | none |
| T2 | Blake Moreno (test T2) | **the applicant's bank statement** | correct bank statement | `DOCUMENT_TYPE_MISMATCH` on the pay stub |
| T3 | Casey Nguyen (test T3) | **pay stub of Morgan Reyes** (same employer and pay) | correct bank statement | `DOCUMENT_NAME_MISMATCH` on the pay stub |
| T4 | Dana Whitfield (test T4) | **photo of the pay stub, cut off below "Earnings"** | correct bank statement | `DOCUMENT_UNREADABLE` on the pay stub |
| T5 | Emerson Blake (test T5) | correct pay stub | **an electricity bill in the applicant's name** | `DOCUMENT_TYPE_MISMATCH` on the bank statement |

- `T1.json` to `T5.json`: one inbox event each (`event_id`, the intake form, and which file goes
  in which slot), in the format `inbox/` already reads.
- `expected.json`: the expected document-check flags per slot, used by the Part F test.
- The correct documents are consistent with their forms: stated income matches the pay stub's
  gross pay × pay periods, both pay frequencies have 2 payroll deposits in September (net pay,
  naming the employer), and every loan is within the rule limits.

Keep this folder as it is in `test_profiles/doc_check/` in the project. Claude Code runs it on a
database copy (Part F3); don't upload these to the real database.

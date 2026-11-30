# Milestone 3 test cases (2026-11-30)

Each case ran on its own copy of `loans.db` and a fresh `receiver.db`, with real worker processes. Official decision mode that ran (read from the official recommendation records): kev (`DECISION_MODE=kev`). Interpretations are drafts for the team to review.

| Case | Demonstrates | Verified by | Actual | Result | Seconds |
|---|---|---|---|---|---|
| Approved run | Review completes; the approved actions occur | Receiver: exactly 1 loan booked, 1 approval notice | recommendation approve; case completed; receiver 1 loan, 1 approval notice | pass | 31.0 |
| Rejection | Action withheld; correct state | Receiver: 0 loans; 1 adverse action notice after its approval; case completed | after denial: denied, receiver {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}; after the notice approval: completed, receiver 0 loans, 1 adverse notice | pass | 40.5 |
| Timeout | Unreviewed case escalates; expired approval isn't executed | Case escalated, then expired; receiver: 0 effects | after the deadline: escalated; after the expiry: expired; after sending resumed: expired, receiver 0 loans, 0 notices | pass | 65.3 |
| Duplicate event | Same inbox event and same approval event twice | One application, one approval, receiver: exactly 1 loan | 1 application; second approval event a duplicate: True; approvals 2 (one per action); receiver 1 loan | pass | 32.0 |
| Lost confirmation | Receiver processes the booking but the confirmation is lost; worker killed and restarted | Worker looks the key up; receiver: still exactly 1 loan; outbox confirmed | killed with booking unconfirmed: True; after restart: lookups 1, book_loan confirmed attempts 1 lookups 1 key app1:book_loan:7b298166b36c1d8ca8dd; receiver still 1 loan | pass | 31.6 |
| Interrupted and resumed | Worker killed mid-workflow | Resumes from saved state; no step twice | killed at step decision (processing); after restart: in_review, 1 application, steps completed twice: none | pass | 30.6 |
| Pending review survives a restart | Case waiting for review; worker and dashboard both stopped and restarted | Case still in_review with the same proposed action and snapshot hash; the approval made after the restart executes; receiver: exactly 1 loan | after restart: in_review, proposed action hash 7b298166b36c (before 7b298166b36c), snapshot f89298058ee3 (before f89298058ee3); approval executed: True; receiver 1 loan; dashboard sessions ran before and after: True, True; starts recorded: dashboard started ×7, worker started ×7 | pass | 33.4 |
| Second approval | Loan above the limit | Waits for the senior officer; booked only after both approvals | recommendation deny; after the loan officer: escalated, receiver 0 loans, approvals ['loan_officer', 'loan_officer']; after the senior officer: completed, receiver 1 loan | pass | 33.0 |
| Kev stopped | Kev doesn't answer during the run | refer, KEV_UNAVAILABLE, no Qwen backup; the officer's approval still executes once | recommendation refer (kev), reasons ["KEV_UNAVAILABLE"]; Qwen decision calls 0; after the approval completed, receiver 1 loan | pass | 35.3 |

## Evidence and interpretation

### Approved run

- Input: S06 inbox file; loan officer approves
- Expected: Receiver: exactly 1 loan booked, 1 approval notice
- Actual: recommendation approve; case completed; receiver 1 loan, 1 approval notice
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by officer.test (loan_officer), hash 7b298166b3, used; send_notice by officer.test (loan_officer), hash 7b298166b3, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:7b298166b36c1d8ca8dd; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:7b298166b36c1d8ca8dd
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: the full path works end to end, from an inbox event through the workflow, the officer's approval bound to the content hash, the outbox, and the receiver, with exactly one effect per action. It doesn't show behavior under load or with a real core system. Next: none for the path itself.

### Rejection

- Input: S09 (planted income mismatch) inbox file; officer denies with INCOME_MISMATCH, LOAN_TO_INCOME_HIGH; then approves the adverse action notice
- Expected: Receiver: 0 loans; 1 adverse action notice after its approval; case completed
- Actual: after denial: denied, receiver {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}; after the notice approval: completed, receiver 0 loans, 1 adverse notice
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> denied (officer_deny); denied -> actions_pending (notice_approved); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; notice_approval done; receiver_confirmation done
- Approvals: send_notice by officer.test (loan_officer), hash 45786c6ac1, used
- Outbox: send_notice confirmed attempts 1 lookups 0 key app1:send_notice:45786c6ac192c6212b18
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 1, 'repeated_keys': 0}
- Interpretation and next action: Draft: denial withholds the booking, and the adverse notice is sent only after its own approval, with the officer's top reasons in plain language. It doesn't test the notice's legal wording, which the team should review. Next: legal review of the template.

### Timeout

- Input: S13 left unreviewed past a 5-second review deadline; a senior officer approves while sending is paused; the approval expires after 4 seconds; sending resumes
- Expected: Case escalated, then expired; receiver: 0 effects
- Actual: after the deadline: escalated; after the expiry: expired; after sending resumed: expired, receiver 0 loans, 0 notices
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> escalated (review_deadline); escalated -> approved (senior_approve); approved -> actions_pending (actions_queued); actions_pending -> expired (approval_expired)
- Events: application_submitted done; review_deadline done; review_decision done; approval_expired done; approval_expired rejected: approval already used or expired
- Approvals: book_loan by senior.test (senior_officer), hash 695819be5c, expired; send_notice by senior.test (senior_officer), hash 695819be5c, expired
- Outbox: book_loan cancelled attempts 0 lookups 0 key app1:book_loan:695819be5c44317cf1bf; send_notice cancelled attempts 0 lookups 0 key app1:send_notice:695819be5c44317cf1bf
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: an unreviewed case escalates on its own, and an approval that wasn't executed in time is never executed, even when sending resumes; the case returns to the queue as expired. The durations were shortened for the test (seconds instead of 48 and 72 hours). Next: none.

### Duplicate event

- Input: the S06 inbox file dropped twice (same event_id); the approval event recorded twice (same event_id)
- Expected: One application, one approval, receiver: exactly 1 loan
- Actual: 1 application; second approval event a duplicate: True; approvals 2 (one per action); receiver 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done (duplicates 1); review_decision done (duplicates 1); receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by officer.test (loan_officer), hash 7b298166b3, used; send_notice by officer.test (loan_officer), hash 7b298166b3, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:7b298166b36c1d8ca8dd; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:7b298166b36c1d8ca8dd
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: duplicates are caught at the event table by the source's event id and counted; even a second approval with a new id would reuse the same idempotency keys. This relies on the source sending a stable event id. Next: none.

### Lost confirmation

- Input: S06 approved; the receiver processes the booking but loses its confirmation; the worker is killed while the booking is unconfirmed, then restarted
- Expected: Worker looks the key up; receiver: still exactly 1 loan; outbox confirmed
- Actual: killed with booking unconfirmed: True; after restart: lookups 1, book_loan confirmed attempts 1 lookups 1 key app1:book_loan:7b298166b36c1d8ca8dd; receiver still 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by officer.test (loan_officer), hash 7b298166b3, used; send_notice by officer.test (loan_officer), hash 7b298166b3, used
- Outbox: book_loan confirmed attempts 1 lookups 1 key app1:book_loan:7b298166b36c1d8ca8dd; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:7b298166b36c1d8ca8dd
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: the 'may have succeeded' case is handled: the restarted worker asks the receiver by idempotency key before retrying, finds the booking, and marks it confirmed without a second send. This depends on the receiver offering a lookup by key. Next: confirm a real core banking system supports idempotency keys and lookup.

### Interrupted and resumed

- Input: S09 inbox file; the worker is killed in the middle of the workflow, then restarted
- Expected: Resumes from saved state; no step twice
- Actual: killed at step decision (processing); after restart: in_review, 1 application, steps completed twice: none
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete)
- Events: application_submitted done
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: state lives in the database, so the restarted worker reclaims the event and continues the same application from its first missing step. The step that was cut off runs again in full (its partial work was never committed). Next: none.

### Pending review survives a restart

- Input: S06 waiting for review; worker and dashboard (a real Streamlit server opened in a headless browser) both stopped and restarted; then the officer approves
- Expected: Case still in_review with the same proposed action and snapshot hash; the approval made after the restart executes; receiver: exactly 1 loan
- Actual: after restart: in_review, proposed action hash 7b298166b36c (before 7b298166b36c), snapshot f89298058ee3 (before f89298058ee3); approval executed: True; receiver 1 loan; dashboard sessions ran before and after: True, True; starts recorded: dashboard started ×7, worker started ×7
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation pending; receiver_confirmation pending
- Approvals: book_loan by officer.test (loan_officer), hash 7b298166b3, used; send_notice by officer.test (loan_officer), hash 7b298166b3, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:7b298166b36c1d8ca8dd; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:7b298166b36c1d8ca8dd
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: a pending review is just a state in the database, so restarting both processes loses nothing: the same proposed action and snapshot are shown, and an approval made afterwards executes once. Next: none.

### Second approval

- Input: S06 for $30,000 (above SECOND_APPROVAL_ABOVE = 25,000); loan officer approves, then the senior officer
- Expected: Waits for the senior officer; booked only after both approvals
- Actual: recommendation deny; after the loan officer: escalated, receiver 0 loans, approvals ['loan_officer', 'loan_officer']; after the senior officer: completed, receiver 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> escalated (officer_disagrees); escalated -> approved (senior_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by officer.test (loan_officer), hash f9313073bb, open; send_notice by officer.test (loan_officer), hash f9313073bb, open; book_loan by senior.test (senior_officer), hash f9313073bb, used; send_notice by senior.test (senior_officer), hash f9313073bb, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:f9313073bbb95dc6db0d; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:f9313073bbb95dc6db0d
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: a large loan waits for the senior officer and is booked only after both approvals; the execution check also requires a senior approval for bookings above the limit. Roles are chosen by name, not authenticated. Next: real sign-in.

### Kev stopped

- Input: S06 inbox file with Kev stopped (KEV_BASE_URL to a closed port); the officer approves
- Expected: refer, KEV_UNAVAILABLE, no Qwen backup; the officer's approval still executes once
- Actual: recommendation refer (kev), reasons ["KEV_UNAVAILABLE"]; Qwen decision calls 0; after the approval completed, receiver 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by officer.test (loan_officer), hash 7b298166b3, used; send_notice by officer.test (loan_officer), hash 7b298166b3, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:7b298166b36c1d8ca8dd; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:7b298166b36c1d8ca8dd
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: with Kev down there is no recommendation and no Qwen backup: the case is saved with its calculations, rules and score, recommended refer and marked KEV_UNAVAILABLE, and the officer's decision still goes through the normal approval and outbox path. Next: none.

## Timelines exported

- docs/timeline_lost_confirmation.png (36 entries: {'restart': 3, 'event': 2, 'transition': 5, 'step': 10, 'kev': 3, 'decision': 2, 'approval': 2, 'outbox': 9}; lookup shown: True; restart shown: True)
- docs/timeline_pending_review_restart.png (37 entries: {'restart': 4, 'event': 4, 'transition': 5, 'step': 10, 'kev': 3, 'decision': 2, 'approval': 2, 'outbox': 7}; lookup shown: False; restart shown: True)

# Milestone 3 test cases (2026-11-04)

Each case ran on its own copy of `loans.db` and a fresh `receiver.db`, with real worker processes. Interpretations are drafts for the team to review.

| Case | Demonstrates | Verified by | Actual | Result | Seconds |
|---|---|---|---|---|---|
| Approved run | Review completes; the approved actions occur | Receiver: exactly 1 loan booked, 1 approval notice | recommendation refer; case completed; receiver 1 loan, 1 approval notice | pass | 25.3 |
| Rejection | Action withheld; correct state | Receiver: 0 loans; 1 adverse action notice after its approval; case completed | after denial: denied, receiver {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}; after the notice approval: completed, receiver 0 loans, 1 adverse notice | pass | 24.2 |
| Timeout | Unreviewed case escalates; expired approval isn't executed | Case escalated, then expired; receiver: 0 effects | after the deadline: escalated; after the expiry: expired; after sending resumed: expired, receiver 0 loans, 0 notices | pass | 41.9 |
| Duplicate event | Same inbox event and same approval event twice | One application, one approval, receiver: exactly 1 loan | 1 application; second approval event a duplicate: True; approvals 2 (one per action); receiver 1 loan | pass | 26.6 |
| Lost confirmation | Receiver processes the booking but the confirmation is lost; worker killed and restarted | Worker looks the key up; receiver: still exactly 1 loan; outbox confirmed | killed with booking unconfirmed: True; after restart: lookups 1, book_loan confirmed attempts 1 lookups 1 key app5:book_loan:b545d8faad65bda08f9d; receiver still 1 loan | pass | 26.3 |
| Interrupted and resumed | Worker killed mid-workflow | Resumes from saved state; no step twice | killed at step pattern_review (processing); after restart: in_review, 1 application, steps completed twice: none | pass | 26.9 |
| Pending review survives a restart | Case waiting for review; worker and dashboard both stopped and restarted | Case still in_review with the same proposed action and snapshot hash; the approval made after the restart executes; receiver: exactly 1 loan | after restart: in_review, proposed action hash d816d114f584 (before d816d114f584), snapshot 427e15904157 (before 427e15904157); approval executed: True; receiver 1 loan; dashboard sessions ran before and after: True, True; starts recorded: dashboard started ×2, worker started ×21 | pass | 36.0 |
| Second approval | Loan above the limit | Waits for the senior officer; booked only after both approvals | after the loan officer: awaiting_second_approval, receiver 0 loans; after the senior officer: completed, receiver 1 loan | pass | 30.4 |

## Evidence and interpretation

### Approved run

- Input: S06 inbox file; loan officer approves
- Expected: Receiver: exactly 1 loan booked, 1 approval notice
- Actual: recommendation refer; case completed; receiver 1 loan, 1 approval notice
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by Ann Officer (loan_officer), hash b72da032ca, used; send_notice by Ann Officer (loan_officer), hash b72da032ca, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app1:book_loan:b72da032cab3ebeb3d80; send_notice confirmed attempts 1 lookups 0 key app1:send_notice:b72da032cab3ebeb3d80
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: the full path works end to end, from an inbox event through the workflow, the officer's approval bound to the content hash, the outbox, and the receiver, with exactly one effect per action. It doesn't show behavior under load or with a real core system. Next: none for the path itself.

### Rejection

- Input: S09 (planted income mismatch) inbox file; officer denies with INCOME_MISMATCH, LOAN_TO_INCOME_HIGH; then approves the adverse action notice
- Expected: Receiver: 0 loans; 1 adverse action notice after its approval; case completed
- Actual: after denial: denied, receiver {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}; after the notice approval: completed, receiver 0 loans, 1 adverse notice
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> denied (officer_deny); denied -> actions_pending (notice_approved); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; notice_approval done; receiver_confirmation done
- Approvals: send_notice by Ann Officer (loan_officer), hash 99484658b4, used
- Outbox: send_notice confirmed attempts 1 lookups 0 key app2:send_notice:99484658b46cfa803f47
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 1, 'repeated_keys': 0}
- Interpretation and next action: Draft: denial withholds the booking, and the adverse notice is sent only after its own approval, with the officer's top reasons in plain language. It doesn't test the notice's legal wording, which the team should review. Next: legal review of the template.

### Timeout

- Input: S13 left unreviewed past a 5-second review deadline; a senior officer approves while sending is paused; the approval expires after 4 seconds; sending resumes
- Expected: Case escalated, then expired; receiver: 0 effects
- Actual: after the deadline: escalated; after the expiry: expired; after sending resumed: expired, receiver 0 loans, 0 notices
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> escalated (review_deadline); escalated -> approved (senior_approve); approved -> actions_pending (actions_queued); actions_pending -> expired (approval_expired)
- Events: application_submitted done; review_deadline done; review_decision done; approval_expired done; approval_expired rejected: approval already used or expired
- Approvals: book_loan by Sam Senior (senior_officer), hash 894064cc8b, expired; send_notice by Sam Senior (senior_officer), hash 894064cc8b, expired
- Outbox: book_loan cancelled attempts 0 lookups 0 key app3:book_loan:894064cc8b6240b4ffb7; send_notice cancelled attempts 0 lookups 0 key app3:send_notice:894064cc8b6240b4ffb7
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: an unreviewed case escalates on its own, and an approval that wasn't executed in time is never executed, even when sending resumes; the case returns to the queue as expired. The durations were shortened for the test (seconds instead of 48 and 72 hours). Next: none.

### Duplicate event

- Input: the S06 inbox file dropped twice (same event_id); the approval event recorded twice (same event_id)
- Expected: One application, one approval, receiver: exactly 1 loan
- Actual: 1 application; second approval event a duplicate: True; approvals 2 (one per action); receiver 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done (duplicates 1); review_decision done (duplicates 1); receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by Ann Officer (loan_officer), hash c068efe957, used; send_notice by Ann Officer (loan_officer), hash c068efe957, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app4:book_loan:c068efe957863f87ed2a; send_notice confirmed attempts 1 lookups 0 key app4:send_notice:c068efe957863f87ed2a
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: duplicates are caught at the event table by the source's event id and counted; even a second approval with a new id would reuse the same idempotency keys. This relies on the source sending a stable event id. Next: none.

### Lost confirmation

- Input: S06 approved; the receiver processes the booking but loses its confirmation; the worker is killed while the booking is unconfirmed, then restarted
- Expected: Worker looks the key up; receiver: still exactly 1 loan; outbox confirmed
- Actual: killed with booking unconfirmed: True; after restart: lookups 1, book_loan confirmed attempts 1 lookups 1 key app5:book_loan:b545d8faad65bda08f9d; receiver still 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by Ann Officer (loan_officer), hash b545d8faad, used; send_notice by Ann Officer (loan_officer), hash b545d8faad, used
- Outbox: book_loan confirmed attempts 1 lookups 1 key app5:book_loan:b545d8faad65bda08f9d; send_notice confirmed attempts 1 lookups 0 key app5:send_notice:b545d8faad65bda08f9d
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: the 'may have succeeded' case is handled: the restarted worker asks the receiver by idempotency key before retrying, finds the booking, and marks it confirmed without a second send. This depends on the receiver offering a lookup by key. Next: confirm a real core banking system supports idempotency keys and lookup.

### Interrupted and resumed

- Input: S09 inbox file; the worker is killed in the middle of the workflow, then restarted
- Expected: Resumes from saved state; no step twice
- Actual: killed at step pattern_review (processing); after restart: in_review, 1 application, steps completed twice: none
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete)
- Events: application_submitted done
- Receiver counts for the case: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: state lives in the database, so the restarted worker reclaims the event and continues the same application from its first missing step. The step that was cut off runs again in full (its partial work was never committed). Next: none.

### Pending review survives a restart

- Input: S06 waiting for review; worker and dashboard (a real Streamlit server opened in a headless browser) both stopped and restarted; then the officer approves
- Expected: Case still in_review with the same proposed action and snapshot hash; the approval made after the restart executes; receiver: exactly 1 loan
- Actual: after restart: in_review, proposed action hash d816d114f584 (before d816d114f584), snapshot 427e15904157 (before 427e15904157); approval executed: True; receiver 1 loan; dashboard sessions ran before and after: True, True; starts recorded: dashboard started ×2, worker started ×21
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> approved (officer_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; receiver_confirmation pending; receiver_confirmation pending
- Approvals: book_loan by Ann Officer (loan_officer), hash d816d114f5, used; send_notice by Ann Officer (loan_officer), hash d816d114f5, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app7:book_loan:d816d114f584311c1632; send_notice confirmed attempts 1 lookups 0 key app7:send_notice:d816d114f584311c1632
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: a pending review is just a state in the database, so restarting both processes loses nothing: the same proposed action and snapshot are shown, and an approval made afterwards executes once. Next: none.

### Second approval

- Input: S06 for $30,000 (above SECOND_APPROVAL_ABOVE = 25,000); loan officer approves, then the senior officer
- Expected: Waits for the senior officer; booked only after both approvals
- Actual: after the loan officer: awaiting_second_approval, receiver 0 loans; after the senior officer: completed, receiver 1 loan
- States: submitted -> processing (start_processing); processing -> in_review (workflow_complete); in_review -> awaiting_second_approval (officer_approve_needs_second); awaiting_second_approval -> approved (senior_approve); approved -> actions_pending (actions_queued); actions_pending -> completed (all_confirmed)
- Events: application_submitted done; review_decision done; review_decision done; receiver_confirmation done; receiver_confirmation done
- Approvals: book_loan by Ann Officer (loan_officer), hash 109e545aab, open; send_notice by Ann Officer (loan_officer), hash 109e545aab, open; book_loan by Sam Senior (senior_officer), hash 109e545aab, used; send_notice by Sam Senior (senior_officer), hash 109e545aab, used
- Outbox: book_loan confirmed attempts 1 lookups 0 key app8:book_loan:109e545aabccc873c2f4; send_notice confirmed attempts 1 lookups 0 key app8:send_notice:109e545aabccc873c2f4
- Receiver counts for the case: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- Interpretation and next action: Draft: a large loan waits for the senior officer and is booked only after both approvals; the execution check also requires a senior approval for bookings above the limit. Roles are chosen by name, not authenticated. Next: real sign-in.

## Timelines exported

- docs/timeline_lost_confirmation.png (50 entries: {'restart': 17, 'event': 2, 'transition': 5, 'step': 9, 'llm': 4, 'approval': 2, 'decision': 2, 'outbox': 9}; lookup shown: True; restart shown: True)
- docs/timeline_pending_review_restart.png (56 entries: {'restart': 23, 'event': 4, 'transition': 5, 'step': 9, 'llm': 4, 'approval': 2, 'decision': 2, 'outbox': 7}; lookup shown: False; restart shown: True)

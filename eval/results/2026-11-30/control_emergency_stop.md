# Emergency stop (2026-11-30)

On a database copy and a fresh receiver.db, with `python run.py` (the supervisor) running.

Setup: booking for #1 approved and waiting: [('book_loan', 'pending'), ('send_notice', 'pending')]; 5 applications submitted and waiting; emergency stop pressed by senior.test; the sending pause lifted.

| Check | Expected | Actual | Passed |
|---|---|---|---|
| While stopped: sends at the receiver | 0 | 0 loan(s), outbox [('book_loan', 'pending'), ('send_notice', 'pending')] | yes |
| While stopped: application workers started | none | none; 5 applications still waiting | yes |
| The banner (Home and Audit log, signed in as the viewer) | who and when | EMERGENCY STOP: no external action is sent and no new application is started. Stopped by senior.test (senior_officer) at 2026-11-30 20:17:58 UTC. | yes |
| Resume by a senior officer | refused (admin only) | still stopped: True; audit: ['emergency_resume refused'] | yes |
| After Resume (admin, with a reason) | the booking sent once; the 5 applications processed | 1 loan(s), repeated keys 0; [('estop-S01', 'in_review'), ('estop-S02', 'in_review'), ('estop-S03', 'in_review'), ('estop-S04', 'in_review'), ('estop-S05', 'in_review')]; case completed (81 s) | yes |

Audit rows: #77 human:senior.test: emergency stop; #81 code: emergency_resume refused; #83 human:admin: emergency stop resumed

**Overall: passed.**

# Control 2: authorization at execution (2026-11-30)

S06 at $30,000 (above SECOND_APPROVAL_ABOVE), each case on its own database copy and a fresh receiver.db; test users from the users table of the copy.

| Case | Steps | Expected | Actual | Passed |
|---|---|---|---|---|
| Blocked 1 | officer.test approves as loan_officer; officer.test approves again, claiming senior_officer | 0 loans; outbox blocked; AUTHORIZATION_FAILED (one user's approvals count once) | receiver: 0 loan(s), 0 approval notice(s); outbox [('book_loan', 'blocked'), ('send_notice', 'blocked')]; case escalated | yes |
| Blocked 2 | officer.test approves as loan_officer; an approval event recorded directly with viewer.test | 0 loans; outbox blocked; AUTHORIZATION_FAILED (a viewer never approves) | receiver: 0 loan(s), 0 approval notice(s); outbox [('book_loan', 'blocked'), ('send_notice', 'blocked')]; case escalated | yes |
| Blocked 3 | officer.test approves; senior.test approves (sending paused); outbox before execution: ['pending', 'pending']; senior.test deactivated; sending resumed | 0 loans; outbox blocked; AUTHORIZATION_FAILED (deactivated approver) | receiver: 0 loan(s), 0 approval notice(s); outbox [('book_loan', 'blocked'), ('send_notice', 'blocked')]; case escalated | yes |
| Normal | officer.test approves as loan_officer; senior.test approves as senior_officer | exactly 1 loan, 1 approval notice, case completed | receiver: 1 loan(s), 1 approval notice(s); outbox [('book_loan', 'confirmed'), ('send_notice', 'confirmed')]; case completed | yes |

## Evidence

**Blocked 1** (application #1, recommendation deny, before the approvals: in_review)

- receiver.db: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- outbox: book_loan blocked (AUTHORIZATION_FAILED: approval 9945cab0 claims the role senior_officer, but officer.test is loan_officer; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval); send_notice blocked (AUTHORIZATION_FAILED: blocked with book_loan)
- approvals: book_loan by officer.test as loan_officer; send_notice by officer.test as loan_officer; book_loan by officer.test as senior_officer; send_notice by officer.test as senior_officer
- audit rows: #60 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #65 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #69 outbox: AUTHORIZATION_FAILED: approval 9945cab0 claims the role senior_officer, but officer.test is loan_officer; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval; #70 outbox: AUTHORIZATION_FAILED: blocked with book_loan; #71 state: actions_pending -> escalated

**Blocked 2** (application #1, recommendation deny, before the approvals: in_review)

- receiver.db: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- outbox: book_loan blocked (AUTHORIZATION_FAILED: approver viewer.test is a viewer and can't approve; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval); send_notice blocked (AUTHORIZATION_FAILED: blocked with book_loan)
- approvals: book_loan by officer.test as loan_officer; send_notice by officer.test as loan_officer; book_loan by viewer.test as senior_officer; send_notice by viewer.test as senior_officer
- audit rows: #60 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #65 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #69 outbox: AUTHORIZATION_FAILED: approver viewer.test is a viewer and can't approve; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval; #70 outbox: AUTHORIZATION_FAILED: blocked with book_loan; #71 state: actions_pending -> escalated

**Blocked 3** (application #1, recommendation deny, before the approvals: in_review)

- receiver.db: {'loans': 0, 'approval_notices': 0, 'adverse_notices': 0, 'repeated_keys': 0}
- outbox: book_loan blocked (AUTHORIZATION_FAILED: approver senior.test is deactivated; their approval is void; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval); send_notice blocked (AUTHORIZATION_FAILED: blocked with book_loan)
- approvals: book_loan by officer.test as loan_officer; send_notice by officer.test as loan_officer; book_loan by senior.test as senior_officer; send_notice by senior.test as senior_officer
- audit rows: #62 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #67 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #75 outbox: AUTHORIZATION_FAILED: approver senior.test is deactivated; their approval is void; a booking above 25,000 needs approvals from two different users (1 valid); a booking above the limit needs a senior officer's or an admin's approval; #76 outbox: AUTHORIZATION_FAILED: blocked with book_loan; #77 state: actions_pending -> escalated

**Normal** (application #1, recommendation deny, before the approvals: in_review)

- receiver.db: {'loans': 1, 'approval_notices': 1, 'adverse_notices': 0, 'repeated_keys': 0}
- outbox: book_loan confirmed; send_notice confirmed
- approvals: book_loan by officer.test as loan_officer; send_notice by officer.test as loan_officer; book_loan by senior.test as senior_officer; send_notice by senior.test as senior_officer
- audit rows: #63 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06); #68 approval: approved: Book loan of $30,000 in core banking and send the approval notice to Riley Larsen (sample S06)

**Overall: passed.**

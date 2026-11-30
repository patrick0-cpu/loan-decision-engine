# Sign-in and roles (2026-11-30)

Streamlit's AppTest on a database copy (the dashboard's pages run in-process; test users from the users table of the copy).

| Check | Detail | Passed |
|---|---|---|
| login page: one column, in order | elements ['Button', 'TextInput', 'TextInput', 'Button']; first button '∅' | yes |
| visibility button: ∅ and hidden by default | label '∅', password field type 1 (1 = password) | yes |
| visibility button: O after one press, ∅ again after a second | after one press ('O', 0), after two ('∅', 1) (type 0 = visible, 1 = hidden) | yes |
| button symbol at 150 px, fields at 20 px | CSS on the page: 150px for the button's label, 20px for both fields | yes |
| wrong password or user name: one message, never which | wrong password: ['user name or password is wrong']; wrong user name: ['user name or password is wrong'] | yes |
| right password signs in | session user {'username': 'officer.test', 'display_name': 'Test Loan Officer', 'role': 'loan_officer'} | yes |
| navigation: Sign out with the name and role | sidebar buttons ['Sign out']; text '**Test Loan Officer** · Loan officer  \n`officer.test`' | yes |
| idle timeout (30 min) | after 31 min idle: login page True (['Signed out after 30 minutes without activity.']); after 29 min: still signed in True | yes |
| role admin: only its controls | {'emergency_stop': True, 'users_section': True, 'worker_controls': True, 'interventions': True, 'decision_form': True, 'submit_enabled': True, 'page_errors': [], 'name_or_role_picker': False} | yes |
| role senior_officer: only its controls | {'emergency_stop': True, 'users_section': False, 'worker_controls': False, 'interventions': True, 'decision_form': True, 'submit_enabled': True, 'page_errors': [], 'name_or_role_picker': False} | yes |
| role loan_officer: only its controls | {'emergency_stop': False, 'users_section': False, 'worker_controls': False, 'interventions': False, 'decision_form': True, 'submit_enabled': True, 'page_errors': [], 'name_or_role_picker': False} | yes |
| role viewer: only its controls | {'emergency_stop': False, 'users_section': False, 'worker_controls': False, 'interventions': False, 'decision_form': False, 'submit_enabled': False, 'page_errors': [], 'name_or_role_picker': False} | yes |
| refused in code: the role table | {'admin': ['review', 'submit', 'senior_approve', 'interventions', 'emergency_stop', 'resume', 'worker_controls', 'users', 'chat'], 'senior_officer': ['review', 'submit', 'senior_approve', 'interventions', 'emergency_stop', 'chat'], 'loan_officer': ['review', 'submit', 'chat'], 'viewer': ['chat']} | yes |
| passwords in no table, log line, audit row or trace | {'loans.db copy (tables)': 0, 'test folder (databases, WAL, MLflow store, logs)': 0, 'project logs, results, docs, MLflow': 0, 'tracked files (git grep)': 0} | yes |

**Overall: passed.**

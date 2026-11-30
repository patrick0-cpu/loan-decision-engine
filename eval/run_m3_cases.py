"""Milestone 3 test cases: human oversight, events, durable execution.

    python eval/run_m3_cases.py                 all eight cases
    python eval/run_m3_cases.py --only "Approved run" "Timeout"

Each case runs on its own copy of loans.db and a fresh receiver.db (the real files are only read),
with real worker processes, so kills and restarts are real. Results go to
eval/results/<date>/m3_cases.md and m3_cases.json; the timelines of the "Lost confirmation" and
"Pending review survives a restart" cases are exported to docs/. Interpretations are drafts for
the team to review.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe") if os.name == "nt" else sys.executable
SAMPLES = ROOT / "samples"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
sys.path.insert(0, str(ROOT))


def _real_db() -> Path:
    """The real loans.db, read from .env itself: after a case activates its copy, DATABASE_URL in
    the environment points at that copy, and the next case must not copy it."""
    from dotenv import dotenv_values
    url = (dotenv_values(ROOT / ".env").get("DATABASE_URL") or "sqlite:///loans.db").replace("sqlite:///", "")
    return Path(url) if Path(url).is_absolute() else ROOT / url


REAL_DB = _real_db()


class Env:
    """One case's isolated copy: loans.db, receiver.db, inbox, uploads."""

    def __init__(self, base: Path, name: str):
        self.dir = base / name.replace(" ", "_").lower()
        self.dir.mkdir(parents=True)
        self.db = self.dir / "loans.db"
        self.receiver = self.dir / "receiver.db"
        self.inbox = self.dir / "inbox"
        src = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
        dst = sqlite3.connect(self.db)
        src.backup(dst)
        dst.close()
        src.close()
        self.procs: list[subprocess.Popen] = []  # killed at the end of the case, even on failure
        self.vars = {"DATABASE_URL": f"sqlite:///{self.db.as_posix()}",
                     "RECEIVER_DATABASE_URL": f"sqlite:///{self.receiver.as_posix()}",
                     "INBOX_DIR": str(self.inbox), "UPLOADS_DIR": str(self.dir / "uploads"),
                     "RECEIVER_RETRY_DELAY_SECONDS": "0", "PYTHONIOENCODING": "utf-8"}

    def activate(self):
        os.environ.update(self.vars)
        if not getattr(self, "_users", False):   # the test users, in this copy only (rule 29)
            self._users = True
            from loan_system import auth
            from loan_system.db import get_engine
            eng = get_engine()
            auth.ensure_test_users(eng)
            eng.dispose()

    def env(self, **extra):
        return dict(os.environ, **self.vars, **{k: str(v) for k, v in extra.items()})

    def worker_once(self, **extra) -> str:
        out = subprocess.run([PY, "-W", "ignore", str(ROOT / "worker.py"), "--once"],
                             env=self.env(**extra), capture_output=True, text=True,
                             encoding="utf-8", timeout=1800, cwd=str(ROOT))
        return out.stdout + out.stderr[-1500:]

    def worker_start(self, **extra) -> subprocess.Popen:
        return self.popen([PY, "-W", "ignore", str(ROOT / "worker.py")],
                          env=self.env(WORKER_POLL_SECONDS=0.5, **extra))

    def popen(self, args, env=None) -> subprocess.Popen:
        p = subprocess.Popen(args, env=env or self.env(), cwd=str(ROOT),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def stop_all(self):
        self.kill(*[p for p in self.procs if p.poll() is None])

    def q(self, sql, *args):
        for attempt in range(10):  # right after a kill, Windows may briefly report disk I/O errors
            c = sqlite3.connect(self.db, timeout=30)
            c.row_factory = sqlite3.Row
            try:
                return [dict(r) for r in c.execute(sql, args).fetchall()]
            except sqlite3.OperationalError as exc:
                if "disk I/O" not in str(exc) or attempt == 9:
                    raise
                time.sleep(1)
            finally:
                c.close()

    def kill(self, *procs):
        """Kill processes, then wait until both databases open again (Windows releases a killed
        process's file handles about a second later)."""
        for p in procs:
            p.kill()
            p.wait()
        for path in (self.db, self.receiver):
            for _ in range(15):
                try:
                    c = sqlite3.connect(path, timeout=30)
                    c.execute("select count(*) from sqlite_master").fetchall()
                    c.close()
                    break
                except sqlite3.OperationalError:
                    time.sleep(1)

    def wait(self, cond, timeout=900, every=0.5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                v = cond()
                if v:
                    return v
            except sqlite3.OperationalError:
                pass
            time.sleep(every)
        return None


def drop(env: Env, sample_id: str, event_id: str, amount=None):
    key = {k["sample_id"]: k for k in json.load(open(SAMPLES / "answer_key.json"))}[sample_id]
    env.inbox.mkdir(parents=True, exist_ok=True)
    docs = {}
    for t in ("pay_stub", "bank_statement"):
        name = f"{event_id}-{key[t]['file']}"
        shutil.copy(SAMPLES / key[t]["file"], env.inbox / name)
        docs[t] = name
    form = dict(key["form"], full_name=key["full_name"])
    if amount is not None:
        form["loan_amnt"] = amount
    (env.inbox / f"{event_id}.json").write_text(json.dumps({"event_id": event_id, "form": form,
                                                             "documents": docs}))


def app_id_for(env: Env, event_id: str):
    r = env.q("select id from applications where source_event_id=?", event_id)
    return r[0]["id"] if r else None


def decide(env: Env, app_id: int, decision: str, officer: str, role: str, codes=(),
           event_id=None, kind=None):
    """Record a reviewer's event exactly as page 4 does (with the content hash shown)."""
    env.activate()
    from sqlalchemy.orm import Session

    from loan_system import events
    from loan_system import oversight
    from loan_system.db import Application, get_engine
    engine = get_engine()
    with Session(engine) as s:
        app = s.get(Application, app_id)
        if kind == "notice":
            review = max((r for r in app.officer_reviews if r.decision == "denied"), key=lambda r: r.id)
            payload = {"application_id": app_id, "officer": officer, "role": role,
                       "content_hash": oversight.proposal(app, "deny", review.reason_codes)["content_hash"]}
            etype = "notice_approval"
        else:
            payload = {"application_id": app_id, "decision": decision, "officer": officer,
                       "role": role, "reason_codes": list(codes),
                       "content_hash": oversight.proposal(app, "approve")["content_hash"]
                       if decision == "approve" else None}
            etype = "review_decision"
    ev, dup = events.record(engine, event_id or events.new_event_id("m3"), etype, "dashboard",
                            payload, application_id=app_id, actor=f"human:{officer}")
    engine.dispose()
    return dup


def control(env: Env, etype: str, officer="senior.test"):
    env.activate()
    from loan_system import events
    from loan_system.db import get_engine
    engine = get_engine()
    events.record(engine, events.new_event_id("m3"), etype, "dashboard", {"officer": officer, "user": officer},
                  actor=f"human:{officer}")
    engine.dispose()


def receiver_counts(env: Env, app_id=None) -> dict:
    env.activate()
    from loan_system import receiver
    from loan_system.receiver import client
    client.dispose()
    e = receiver.effects()
    rows = [r for r in e["rows"] if app_id is None or r["application_id"] == app_id]
    return {"loans": sum(r["kind"] == "book_loan" for r in rows),
            "approval_notices": sum(r["notice_type"] == "approval" for r in rows),
            "adverse_notices": sum(r["notice_type"] == "adverse_action" for r in rows),
            "repeated_keys": sum(r["repeats"] for r in rows)}


def set_faults(env: Env, **kw):
    env.activate()
    from loan_system import receiver
    from loan_system.receiver import client
    client.dispose()
    receiver.set_faults(**kw)


def evidence(env: Env, app_id) -> dict:
    if app_id is None:
        return {}
    states = [f"{r['details']}" for r in env.q(
        "select json_extract(details,'$.state_from') || ' -> ' || json_extract(details,'$.state_to') "
        "|| ' (' || json_extract(details,'$.event') || ')' as details from audit_log "
        "where application_id=? and step='state' and action != 'transition rejected' order by id", app_id)]
    return {
        "application_id": app_id,
        "status": env.q("select status from applications where id=?", app_id)[0]["status"],
        "states": states,
        "events": [f"{r['type']} {r['status']}" + (f" (duplicates {r['duplicates']})" if r["duplicates"] else "")
                   + (f": {r['error'][:90]}" if r["error"] else "")
                   for r in env.q("select type, status, duplicates, error from events where "
                                  "application_id=? or json_extract(payload,'$.application_id')=? order by id",
                                  app_id, app_id)],
        "approvals": [f"{r['action']} by {r['decided_by']} ({r['role']}), hash {r['h']}, "
                      f"{'used' if r['used_at'] else 'expired' if r['expired_at'] else 'open'}"
                      for r in env.q("select action, decided_by, role, substr(content_hash,1,10) h, used_at, "
                                     "expired_at from approvals where application_id=? order by created_at", app_id)],
        "outbox": [f"{r['action']} {r['status']} attempts {r['attempts']} lookups {r['lookups']} key {r['idempotency_key']}"
                   for r in env.q("select action, status, attempts, lookups, idempotency_key from outbox "
                                  "where application_id=? order by created_at", app_id)],
        "receiver": receiver_counts(env, app_id),
        "audit_rows": env.q("select count(*) n from audit_log where application_id=?", app_id)[0]["n"],
    }


def steps_completed_twice(env: Env, app_id) -> dict:
    rows = env.q("select action from audit_log where application_id=? and action in ("
                 "'ran financial calculations','checked rules','scored default risk','input snapshot built',"
                 "'recommendation written','validation passed','validation failed',"
                 "'marked for additional review','not marked')", app_id)
    counts = {}
    for r in rows:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    return {k: v for k, v in counts.items() if v > 1}


# ----------------------------------------------------------------------------- the cases

def case_approved(env: Env) -> dict:
    drop(env, "S06", "m3-approved")
    env.worker_once()
    a = app_id_for(env, "m3-approved")
    rec = env.q("select recommendation from recommendations where application_id=? and official is not 0", a)
    decide(env, a, "approve", "officer.test", "loan_officer")
    env.worker_once()
    ev = evidence(env, a)
    ok = ev["status"] == "completed" and ev["receiver"]["loans"] == 1 and ev["receiver"]["approval_notices"] == 1
    return dict(input="S06 inbox file; loan officer approves", ok=ok,
                actual=f"recommendation {rec[0]['recommendation'] if rec else None}; case {ev['status']}; receiver "
                       f"{ev['receiver']['loans']} loan, {ev['receiver']['approval_notices']} approval notice",
                evidence=ev, interpretation=(
                    "Draft: the full path works end to end, from an inbox event through the workflow, the "
                    "officer's approval bound to the content hash, the outbox, and the receiver, with exactly "
                    "one effect per action. It doesn't show behavior under load or with a real core system. "
                    "Next: none for the path itself."))


def case_rejection(env: Env) -> dict:
    drop(env, "S09", "m3-rejection")
    env.worker_once()
    a = app_id_for(env, "m3-rejection")
    decide(env, a, "deny", "officer.test", "loan_officer", codes=["INCOME_MISMATCH", "LOAN_TO_INCOME_HIGH"])
    env.worker_once()
    mid = evidence(env, a)
    decide(env, a, None, "officer.test", "loan_officer", kind="notice")
    env.worker_once()
    ev = evidence(env, a)
    ok = (mid["status"] == "denied" and mid["receiver"]["adverse_notices"] == 0 and ev["receiver"]["loans"] == 0
          and ev["receiver"]["adverse_notices"] == 1 and ev["status"] == "completed")
    return dict(input="S09 (planted income mismatch) inbox file; officer denies with INCOME_MISMATCH, "
                      "LOAN_TO_INCOME_HIGH; then approves the adverse action notice", ok=ok,
                actual=f"after denial: {mid['status']}, receiver {mid['receiver']}; after the notice approval: "
                       f"{ev['status']}, receiver {ev['receiver']['loans']} loans, {ev['receiver']['adverse_notices']} "
                       "adverse notice",
                evidence=ev, interpretation=(
                    "Draft: denial withholds the booking, and the adverse notice is sent only after its own "
                    "approval, with the officer's top reasons in plain language. It doesn't test the notice's "
                    "legal wording, which the team should review. Next: legal review of the template."))


def case_timeout(env: Env) -> dict:
    drop(env, "S13", "m3-timeout")
    env.worker_once()
    a = app_id_for(env, "m3-timeout")
    time.sleep(6)
    env.worker_once(REVIEW_DEADLINE_SECONDS=5)  # the deadline passes: escalated
    escalated = evidence(env, a)["status"]
    control(env, "pause_sending")  # hold execution so the approval can expire unexecuted
    env.worker_once(REVIEW_DEADLINE_SECONDS=5)
    decide(env, a, "approve", "senior.test", "senior_officer")
    env.worker_once(REVIEW_DEADLINE_SECONDS=5, APPROVAL_EXPIRY_SECONDS=4)
    time.sleep(6)
    env.worker_once(REVIEW_DEADLINE_SECONDS=5, APPROVAL_EXPIRY_SECONDS=4)
    expired = evidence(env, a)["status"]
    control(env, "resume_sending")
    env.worker_once(REVIEW_DEADLINE_HOURS=48)
    ev = evidence(env, a)
    rc = ev["receiver"]
    ok = escalated == "escalated" and expired == "expired" and ev["status"] == "expired" and \
        rc["loans"] == 0 and rc["approval_notices"] == 0
    return dict(input="S13 left unreviewed past a 5-second review deadline; a senior officer approves "
                      "while sending is paused; the approval expires after 4 seconds; sending resumes",
                ok=ok, actual=f"after the deadline: {escalated}; after the expiry: {expired}; after sending "
                              f"resumed: {ev['status']}, receiver {rc['loans']} loans, {rc['approval_notices']} notices",
                evidence=ev, interpretation=(
                    "Draft: an unreviewed case escalates on its own, and an approval that wasn't executed in "
                    "time is never executed, even when sending resumes; the case returns to the queue as "
                    "expired. The durations were shortened for the test (seconds instead of 48 and 72 hours). "
                    "Next: none."))


def case_duplicate(env: Env) -> dict:
    drop(env, "S06", "m3-duplicate")
    env.worker_once()
    drop(env, "S06", "m3-duplicate")  # the same inbox event again
    env.worker_once()
    a = app_id_for(env, "m3-duplicate")
    apps = env.q("select count(*) n from applications where source_event_id='m3-duplicate'")[0]["n"]
    dup1 = decide(env, a, "approve", "officer.test", "loan_officer", event_id="m3-duplicate-approval")
    dup2 = decide(env, a, "approve", "officer.test", "loan_officer", event_id="m3-duplicate-approval")
    env.worker_once()
    ev = evidence(env, a)
    approvals = len({r for r in ev["approvals"]})
    ok = apps == 1 and ev["receiver"]["loans"] == 1 and dup2 and not dup1 and len(ev["approvals"]) == 2
    return dict(input="the S06 inbox file dropped twice (same event_id); the approval event recorded twice "
                      "(same event_id)", ok=ok,
                actual=f"{apps} application; second approval event a duplicate: {dup2}; approvals {len(ev['approvals'])} "
                       f"(one per action); receiver {ev['receiver']['loans']} loan",
                evidence=ev, interpretation=(
                    "Draft: duplicates are caught at the event table by the source's event id and counted; "
                    "even a second approval with a new id would reuse the same idempotency keys. This relies on "
                    "the source sending a stable event id. Next: none."))


def case_lost_confirmation(env: Env) -> dict:
    drop(env, "S06", "m3-lost")
    env.worker_once()
    a = app_id_for(env, "m3-lost")
    set_faults(env, lose_confirmation_next=1)
    decide(env, a, "approve", "officer.test", "loan_officer")
    w = env.worker_start()
    hit = env.wait(lambda: env.q("select status from outbox where application_id=? and action='book_loan' "
                                 "and status='unconfirmed'", a), timeout=300, every=0.2)
    env.kill(w)
    before = evidence(env, a)
    env.worker_once()
    ev = evidence(env, a)
    lookups = env.q("select count(*) n from audit_log where application_id=? and action='lookup after "
                    "unconfirmed send'", a)[0]["n"]
    book = [o for o in ev["outbox"] if o.startswith("book_loan")]
    ok = bool(hit) and ev["receiver"]["loans"] == 1 and lookups >= 1 and book and "confirmed" in book[0]
    return dict(input="S06 approved; the receiver processes the booking but loses its confirmation; the "
                      "worker is killed while the booking is unconfirmed, then restarted", ok=ok,
                actual=f"killed with booking unconfirmed: {bool(hit)}; after restart: lookups {lookups}, "
                       f"{book[0] if book else 'no booking'}; receiver still {ev['receiver']['loans']} loan",
                evidence=dict(ev, before_restart=before["outbox"]), interpretation=(
                    "Draft: the 'may have succeeded' case is handled: the restarted worker asks the receiver by "
                    "idempotency key before retrying, finds the booking, and marks it confirmed without a "
                    "second send. This depends on the receiver offering a lookup by key. Next: confirm a real "
                    "core banking system supports idempotency keys and lookup."), app_id=a)


def case_interrupted(env: Env) -> dict:
    drop(env, "S09", "m3-interrupted")
    w = env.worker_start()
    step = env.wait(lambda: (r := env.q("select current_step from applications where source_event_id="
                                        "'m3-interrupted'")) and r[0]["current_step"] in
                    ("consistency_check", "risk_scoring", "snapshot", "decision") and r[0]["current_step"],
                    timeout=600, every=0.2)
    env.kill(w)
    a = app_id_for(env, "m3-interrupted")
    mid = env.q("select status, current_step from applications where id=?", a)[0]
    env.worker_once(EVENT_CLAIM_TIMEOUT_SECONDS=1)
    ev = evidence(env, a)
    twice = steps_completed_twice(env, a)
    apps = env.q("select count(*) n from applications where source_event_id='m3-interrupted'")[0]["n"]
    ok = ev["status"] == "in_review" and not twice and apps == 1
    return dict(input="S09 inbox file; the worker is killed in the middle of the workflow, then restarted",
                ok=ok, actual=f"killed at step {step} ({mid['status']}); after restart: {ev['status']}, "
                              f"{apps} application, steps completed twice: {twice or 'none'}",
                evidence=ev, interpretation=(
                    "Draft: state lives in the database, so the restarted worker reclaims the event and "
                    "continues the same application from its first missing step. The step that was cut off "
                    "runs again in full (its partial work was never committed). Next: none."))


def case_pending_restart(env: Env) -> dict:
    drop(env, "S06", "m3-pending")
    w = env.worker_start()
    a = env.wait(lambda: (r := env.q("select id, status from applications where source_event_id='m3-pending'"))
                 and r[0]["status"] == "in_review" and r[0]["id"], timeout=600)
    env.activate()
    from sqlalchemy.orm import Session

    from loan_system import oversight
    from loan_system.db import Application, get_engine
    engine = get_engine()
    with Session(engine) as s:
        app = s.get(Application, a)
        before = oversight.proposal(app, "approve")
    engine.dispose()
    port = 8611
    dash = env.popen([PY, "-m", "streamlit", "run", str(ROOT / "app" / "Home.py"),
                      "--server.headless", "true", "--server.port", str(port)])
    dash_first = _open_dashboard(env, port)
    env.kill(w, dash)                               # both stopped
    w = env.worker_start()                          # both restarted
    dash = env.popen([PY, "-m", "streamlit", "run", str(ROOT / "app" / "Home.py"),
                      "--server.headless", "true", "--server.port", str(port)])
    dash_again = _open_dashboard(env, port)
    engine = get_engine()
    with Session(engine) as s:
        app = s.get(Application, a)
        after = oversight.proposal(app, "approve")
        status_after = app.status
    engine.dispose()
    decide(env, a, "approve", "officer.test", "loan_officer")
    done = env.wait(lambda: env.q("select status from applications where id=? and status='completed'", a),
                    timeout=300)
    env.kill(w, dash)
    ev = evidence(env, a)
    starts = env.q("select action, count(*) n from audit_log where action in ('worker started','dashboard started') "
                   "group by action")
    ok = (dash_first and dash_again and status_after == "in_review"
          and before["content_hash"] == after["content_hash"]
          and before["snapshot_hash"] == after["snapshot_hash"] and bool(done)
          and ev["receiver"]["loans"] == 1)
    return dict(input="S06 waiting for review; worker and dashboard (a real Streamlit server opened in a "
                      "headless browser) both stopped and restarted; then the officer approves", ok=ok,
                actual=f"after restart: {status_after}, proposed action hash {after['content_hash'][:12]} "
                       f"(before {before['content_hash'][:12]}), snapshot {after['snapshot_hash'][:12]} "
                       f"(before {before['snapshot_hash'][:12]}); approval executed: {bool(done)}; receiver "
                       f"{ev['receiver']['loans']} loan; dashboard sessions ran before and after: "
                       f"{dash_first}, {dash_again}; starts recorded: "
                       + ", ".join(f"{r['action']} ×{r['n']}" for r in starts),
                evidence=ev, interpretation=(
                    "Draft: a pending review is just a state in the database, so restarting both processes "
                    "loses nothing: the same proposed action and snapshot are shown, and an approval made "
                    "afterwards executes once. Next: none."), app_id=a)


def _open_dashboard(env: "Env", port: int, timeout: int = 90) -> bool:
    """Wait for the Streamlit server, then open the page in headless Chrome and keep it open
    until the dashboard's script has run (its "dashboard started" audit row appears)."""
    import urllib.request
    for _ in range(60):
        try:
            if urllib.request.urlopen(f"http://localhost:{port}/_stcore/health", timeout=2).status == 200:
                break
        except Exception:  # noqa: BLE001
            time.sleep(1)
    if not Path(CHROME).exists():
        return False
    before = env.q("select count(*) n from audit_log where action='dashboard started'")[0]["n"]
    prof = tempfile.mkdtemp(prefix="m3_chrome_")
    chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}",
                               "--no-first-run", f"http://localhost:{port}/"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = bool(env.wait(lambda: env.q("select count(*) n from audit_log where action='dashboard "
                                     "started'")[0]["n"] > before, timeout=timeout, every=1))
    chrome.kill()
    chrome.wait()
    shutil.rmtree(prof, ignore_errors=True)
    return ok


def case_second_approval(env: Env) -> dict:
    drop(env, "S06", "m3-second", amount=30000)
    env.worker_once()
    a = app_id_for(env, "m3-second")
    rec = env.q("select recommendation from recommendations where application_id=? and official is not 0", a)
    decide(env, a, "approve", "officer.test", "loan_officer")
    env.worker_once()
    waiting = evidence(env, a)
    approvals_before = env.q("select role from approvals where application_id=?", a)
    decide(env, a, "approve", "senior.test", "senior_officer")
    env.worker_once()
    ev = evidence(env, a)
    # Waiting for the senior officer: awaiting_second_approval (the amount rule), or escalated when
    # the loan officer's approval also disagrees with the recommendation (D2); either way nothing
    # is booked until the senior officer approves.
    ok = (waiting["status"] in ("awaiting_second_approval", "escalated") and waiting["receiver"]["loans"] == 0
          and ev["status"] == "completed" and ev["receiver"]["loans"] == 1)
    return dict(input="S06 for $30,000 (above SECOND_APPROVAL_ABOVE = 25,000); loan officer approves, then "
                      "the senior officer", ok=ok,
                actual=f"recommendation {rec[0]['recommendation'] if rec else None}; after the loan officer: "
                       f"{waiting['status']}, receiver {waiting['receiver']['loans']} loans, approvals "
                       f"{[r['role'] for r in approvals_before]}; after the senior officer: {ev['status']}, "
                       f"receiver {ev['receiver']['loans']} loan",
                evidence=ev, interpretation=(
                    "Draft: a large loan waits for the senior officer and is booked only after both "
                    "approvals; the execution check also requires a senior approval for bookings above the "
                    "limit. Roles are chosen by name, not authenticated. Next: real sign-in."))


def case_kev_stopped(env: Env) -> dict:
    drop(env, "S06", "m3-kev-stopped")
    out = env.worker_once(KEV_BASE_URL="http://localhost:8999")  # nothing listens there
    a = app_id_for(env, "m3-kev-stopped")
    rec = env.q("select recommendation, review_reasons, mode from recommendations where application_id=? "
                "and official is not 0", a)
    qwen_calls = env.q("select count(*) n from audit_log where application_id=? and step='decision' "
                       "and actor='model'", a)[0]["n"]
    decide(env, a, "approve", "officer.test", "loan_officer")
    env.worker_once(KEV_BASE_URL="http://localhost:8999")
    ev = evidence(env, a)
    r0 = rec[0] if rec else {}
    ok = (r0.get("recommendation") == "refer" and "KEV_UNAVAILABLE" in (r0.get("review_reasons") or "")
          and qwen_calls == 0 and ev["status"] == "completed" and ev["receiver"]["loans"] == 1)
    return dict(input="S06 inbox file with Kev stopped (KEV_BASE_URL to a closed port); the officer "
                      "approves", ok=ok,
                actual=f"recommendation {r0.get('recommendation')} ({r0.get('mode')}), reasons "
                       f"{r0.get('review_reasons')}; Qwen decision calls {qwen_calls}; after the approval "
                       f"{ev['status']}, receiver {ev['receiver']['loans']} loan",
                evidence=ev, interpretation=(
                    "Draft: with Kev down there is no recommendation and no Qwen backup: the case is "
                    "saved with its calculations, rules and score, recommended refer and marked "
                    "KEV_UNAVAILABLE, and the officer's decision still goes through the normal "
                    "approval and outbox path. Next: none."))


CASES = [
    ("Approved run", "Review completes; the approved actions occur",
     "Receiver: exactly 1 loan booked, 1 approval notice", case_approved),
    ("Rejection", "Action withheld; correct state",
     "Receiver: 0 loans; 1 adverse action notice after its approval; case completed", case_rejection),
    ("Timeout", "Unreviewed case escalates; expired approval isn't executed",
     "Case escalated, then expired; receiver: 0 effects", case_timeout),
    ("Duplicate event", "Same inbox event and same approval event twice",
     "One application, one approval, receiver: exactly 1 loan", case_duplicate),
    ("Lost confirmation", "Receiver processes the booking but the confirmation is lost; worker killed and restarted",
     "Worker looks the key up; receiver: still exactly 1 loan; outbox confirmed", case_lost_confirmation),
    ("Interrupted and resumed", "Worker killed mid-workflow", "Resumes from saved state; no step twice",
     case_interrupted),
    ("Pending review survives a restart", "Case waiting for review; worker and dashboard both stopped and restarted",
     "Case still in_review with the same proposed action and snapshot hash; the approval made after the "
     "restart executes; receiver: exactly 1 loan", case_pending_restart),
    ("Second approval", "Loan above the limit", "Waits for the senior officer; booked only after both approvals",
     case_second_approval),
    ("Kev stopped", "Kev doesn't answer during the run", "refer, KEV_UNAVAILABLE, no Qwen backup; the "
     "officer's approval still executes once", case_kev_stopped),
]


def export_timeline(env: Env, app_id: int, name: str, title: str, docs: Path) -> str:
    env.activate()
    from sqlalchemy.orm import Session

    from loan_system import timeline
    from loan_system import timeline_chart
    from loan_system.db import get_engine
    engine = get_engine()
    with Session(engine) as s:
        entries = timeline.build_all(s, app_id)
    engine.dispose()
    fig = timeline_chart.figure(entries, title)
    fig.update_layout(width=1400, template="plotly_white")
    docs.mkdir(exist_ok=True)
    path = docs / f"{name}.png"
    fig.write_image(str(path), scale=1)
    # A second image zoomed on the oversight phase (review decision to the end), where the
    # approval, the sends, the lookup and the restarts happen within seconds.
    from datetime import timedelta
    review = [e.start for e in entries if e.kind in ("decision", "approval")]
    if review:
        start = min(review)
        before = [e.start for e in entries if e.kind == "restart" and e.start <= start
                  and start - e.start <= timedelta(minutes=3)]
        start = min(before + [start]) - timedelta(seconds=3)  # include the restart before it
        end = max((e.end or e.start) for e in entries) + timedelta(seconds=2)
        zoom = timeline_chart.figure([e for e in entries if (e.end or e.start) >= start],
                                     title + " (review and execution)")
        zoom.update_layout(width=1400, template="plotly_white")
        zoom.update_xaxes(range=[start.isoformat(), end.isoformat()])
        zoom.write_image(str(docs / f"{name}_actions.png"), scale=1)
    kinds = {}
    for e in entries:
        kinds[e.kind] = kinds.get(e.kind, 0) + 1
    names = [e.name for e in entries]
    shown = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()
    return f"{shown} ({len(entries)} entries: {kinds}; " \
           f"lookup shown: {any('lookup' in n for n in names)}; restart shown: " \
           f"{any(n in ('worker started', 'dashboard started') for n in names)})"


def official_modes(db: Path) -> list[str]:
    """The decision modes of the official recommendation records in a case's database."""
    try:
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            return sorted({m for (m,) in c.execute(
                "SELECT DISTINCT mode FROM recommendations WHERE official IS NOT 0") if m})
        finally:
            c.close()
    except sqlite3.Error:
        return []


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", nargs="*", help="case names to run")
    p.add_argument("--out", default=str(ROOT / "eval" / "results"),
                   help="results folder; with a folder other than the default, the timeline "
                        "images go there too instead of docs/")
    p.add_argument("--keep", action="store_true", help="keep the case databases (prints where)")
    args = p.parse_args()
    base = Path(tempfile.mkdtemp(prefix="loan_m3_"))
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = Path(args.out) / date
    out.mkdir(parents=True, exist_ok=True)
    results, exports = [], []
    images = ROOT / "docs" if Path(args.out).resolve() == (ROOT / "eval" / "results").resolve() else out
    modes_ran: set = set()
    try:
        for name, demonstrates, verified_by, fn in CASES:
            if args.only and name not in args.only:
                continue
            env = Env(base, name)
            t0 = time.time()
            print(f"[running] {name}", flush=True)
            try:
                r = fn(env)
            except Exception as exc:  # noqa: BLE001 - report honestly and continue
                import traceback
                r = dict(input="", ok=False, actual=f"error: {type(exc).__name__}: {exc}",
                         evidence={"traceback": traceback.format_exc(limit=4)},
                         interpretation="Draft: the case did not run to the end; see the error.")
            finally:
                env.stop_all()
            r["decision_modes"] = official_modes(env.db)
            modes_ran.update(r["decision_modes"])
            r.update(case=name, demonstrates=demonstrates, expected=verified_by,
                     seconds=round(time.time() - t0, 1))
            if name == "Lost confirmation" and r.get("app_id"):
                exports.append(export_timeline(env, r["app_id"], "timeline_lost_confirmation",
                                               "Run timeline: lost confirmation", images))
            if name == "Pending review survives a restart" and r.get("app_id"):
                exports.append(export_timeline(env, r["app_id"], "timeline_pending_review_restart",
                                               "Run timeline: pending review survives a restart", images))
            results.append(r)
            print(f"[{'pass' if r['ok'] else 'FAIL'}] {name}: {r['actual']}", flush=True)
    finally:
        from loan_system.receiver import client
        client.dispose()
        if args.keep:
            print(f"Case databases kept in {base}")
        else:
            shutil.rmtree(base, ignore_errors=True)
    (out / "m3_cases.json").write_text(json.dumps({"date": date, "cases": results, "timelines": exports},
                                                  indent=1, default=str))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("m3_cases", out / "m3_cases.json")
    except Exception:  # noqa: BLE001
        pass
    lines = [f"# Milestone 3 test cases ({date})", "",
             "Each case ran on its own copy of `loans.db` and a fresh `receiver.db`, with real worker "
             "processes. Official decision mode that ran (read from the official recommendation "
             f"records): {', '.join(sorted(modes_ran)) or 'none recorded'} "
             f"(`DECISION_MODE={os.getenv('DECISION_MODE') or 'kev'}`). Interpretations are "
             "drafts for the team to review.", "",
             "| Case | Demonstrates | Verified by | Actual | Result | Seconds |", "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['case']} | {r['demonstrates']} | {r['expected']} | {r['actual']} | "
                     f"{'pass' if r['ok'] else 'FAIL'} | {r['seconds']} |")
    lines += ["", "## Evidence and interpretation", ""]
    for r in results:
        ev = r.get("evidence") or {}
        lines += [f"### {r['case']}", "", f"- Input: {r['input']}", f"- Expected: {r['expected']}",
                  f"- Actual: {r['actual']}"]
        for k in ("states", "events", "approvals", "outbox"):
            if ev.get(k):
                lines.append(f"- {k.capitalize()}: " + "; ".join(ev[k]))
        if ev.get("receiver"):
            lines.append(f"- Receiver counts for the case: {ev['receiver']}")
        if ev.get("traceback"):
            lines.append(f"- Error: `{ev['traceback'][-300:]}`")
        lines += [f"- Interpretation and next action: {r['interpretation']}", ""]
    if exports:
        lines += ["## Timelines exported", ""] + [f"- {e}" for e in exports]
    (out / "m3_cases.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {out / 'm3_cases.md'}")
    print("\n".join(exports))


if __name__ == "__main__":
    main()

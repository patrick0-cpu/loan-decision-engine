"""Measured quantities and the cost model (Part L).

    python eval/cost_model.py [--samples 10]

On a copy of loans.db and a fresh receiver.db, with the official setup (Kev as the decision mode,
EXTRACTION_MODE=hybrid): the samples go through the inbox and the worker as in production. Each
one is opened and approved on page 4 (a scripted officer in Streamlit's AppTest, so the
"opened case" -> decision time is a test measurement, not a production figure), and the worker
carries out the actions. Three chat questions measure the assistant per question.

Everything is read back from the audit log, the tables and the receiver; prices come from
eval/prices/prices_<date>.json (OpenRouter provider range and the BLS wage, each with its URL
and date). Writes eval/results/<date>/cost_model.md and .json.
"""
import argparse
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe") if os.name == "nt" else sys.executable
VOLUMES = {"team assumption (45,000 loans as one year)": 3750, "half": 1875, "double": 7500}
TARGET_PROCESSING_S = 120          # submitted -> recommendation ready (team target)
TARGET_FULL_CASE_H = 48            # submitted -> decision carried out (team target)


def med(xs):
    return round(statistics.median(xs), 3) if xs else None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--samples", type=int, default=10)
    args = p.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loan_cost_"))
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    real = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
    real = Path(real) if Path(real).is_absolute() else ROOT / real
    db = work / "cost.db"
    src, dst = sqlite3.connect(f"file:{real}?mode=ro", uri=True), sqlite3.connect(db)
    src.backup(dst)
    dst.close()
    src.close()
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db.as_posix()}",
               RECEIVER_DATABASE_URL=f"sqlite:///{(work / 'receiver.db').as_posix()}",
               INBOX_DIR=str(work / "inbox"), UPLOADS_DIR=str(work / "uploads"),
               DECISION_MODE="kev", EXTRACTION_MODE="hybrid", RECEIVER_RETRY_DELAY_SECONDS="0",
               PYTHONIOENCODING="utf-8")
    os.environ.update({k: env[k] for k in ("DATABASE_URL", "RECEIVER_DATABASE_URL", "INBOX_DIR",
                                           "UPLOADS_DIR", "DECISION_MODE", "EXTRACTION_MODE")})
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "app"))
    keys = json.load(open(ROOT / "samples" / "answer_key.json"))[:args.samples]
    inbox = work / "inbox"
    inbox.mkdir(parents=True)

    def worker(**extra):
        out = subprocess.run([PY, "-W", "ignore", str(ROOT / "worker.py"), "--once"], cwd=str(ROOT),
                             env=dict(env, **extra), capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=3600)
        if out.returncode:
            print("worker failed:", out.stderr[-800:], flush=True)

    db_before = db.stat().st_size
    # 1. Applications arrive through the inbox; the worker runs the workflow.
    for n, k in enumerate(keys):
        docs = {}
        for t in ("pay_stub", "bank_statement"):
            shutil.copy(ROOT / "samples" / k[t]["file"], inbox / f"cost{n}-{k[t]['file']}")
            docs[t] = f"cost{n}-{k[t]['file']}"
        (inbox / f"cost-{n}.json").write_text(json.dumps({"event_id": f"cost-{n}", "form": dict(
            k["form"], full_name=k["full_name"]), "documents": docs}))
        worker()
    # 2. A scripted officer opens each case on page 4 and approves it; the worker executes.
    from streamlit.testing.v1 import AppTest
    from loan_system import auth
    from loan_system.db import get_engine as _ge
    auth.ensure_test_users(_ge())
    con = sqlite3.connect(db)
    ids = [r[0] for r in con.execute("select id from applications where source_event_id like 'cost-%' order by id")]
    con.close()
    print(f"{len(ids)} applications in review", flush=True)
    def approve_on_page4(app_id: int, senior: bool):
        at = AppTest.from_file(str(ROOT / "app" / "pages" / "4_Officer_review_queue.py"), default_timeout=300)
        at.session_state["open_case"] = app_id
        # signed in as a test user (created in this copy): the role comes from the sign-in
        at.session_state["user"] = ({"username": "senior.test", "display_name": "Test Senior Officer",
                                     "role": "senior_officer"} if senior else
                                    {"username": "officer.test", "display_name": "Test Loan Officer",
                                     "role": "loan_officer"})
        at.session_state["last_active"] = __import__("time").time()
        at.run()
        radio = [w for w in at.radio if w.label.startswith("Decision")]
        if radio:
            radio[0].set_value("Approve")  # inside the form: no run until the submit click
            [b for b in at.button if b.label == "Record decision"][0].click().run()

    # Approve every case; escalated or above-the-limit cases need the senior officer too.
    for _ in range(3):
        con = sqlite3.connect(db)
        waiting = con.execute("select id, status from applications where id in (%s) and status in "
                              "('in_review', 'escalated', 'awaiting_second_approval')"
                              % ",".join(map(str, ids))).fetchall()
        con.close()
        if not waiting:
            break
        for app_id, status in waiting:
            approve_on_page4(app_id, senior=status != "in_review")
        worker()
    con = sqlite3.connect(db)
    print("events:", con.execute("select type, status, count(*) from events group by 1, 2").fetchall(), flush=True)
    con.close()
    for _ in range(3):
        worker()
    # 3. The chat assistant, three questions.
    from loan_system.assistant import ask
    from loan_system.db import get_engine
    from loan_system.risk_scorer import RiskScorer, latest_model_path
    from loan_system import llm
    engine = get_engine()
    scorer = RiskScorer(latest_model_path())
    chat = []
    if llm.available():
        for q in ("What is the default rate by loan purpose?", "How many applications are in review?",
                  "Explain the risk score of application %d." % ids[0]):
            t0 = time.monotonic()
            a = ask(q, [], engine=engine, scorer=scorer, context_app_id=None)
            chat.append({"question": q, "seconds": round(time.monotonic() - t0, 2),
                         "tool_calls": len(a.tool_calls)})
    engine.dispose()

    # ---------------------------------------------------------------- read everything back
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    q = lambda sql, *a: [dict(r) for r in con.execute(sql, a).fetchall()]  # noqa: E731
    apps = q("select id, status, created_at from applications where id in (%s)" % ",".join(map(str, ids)))
    completed = [a["id"] for a in apps if a["status"] == "completed"]
    audit = q("select id, application_id, step, actor, action, details, created_at from audit_log")
    per_app = defaultdict(list)
    for r in audit:
        r["details"] = json.loads(r["details"] or "{}")
        per_app[r["application_id"]].append(r)
    calls = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "images": 0,
                                 "retries": 0, "seconds": 0.0})
    step_seconds = defaultdict(list)
    processing, full_case, review = [], [], []
    app_rows = []  # per application: processing time and the time spent waiting for Kev
    for a in ids:
        rows = per_app[a]
        kev_s = sum((r["details"].get("duration_seconds") or 0) for r in rows
                    if r["actor"] == "kev" and r["action"] == "kev request")
        for r in rows:
            d = r["details"]
            if r["actor"] == "model" and r["action"].startswith("llm call"):
                key = ("qwen " + ("vision fallback" if r["step"] == "document_reader" else
                                  "chat" if r["step"] == "assistant" else r["step"]))
            elif r["actor"] == "kev" and r["action"] == "kev request":
                key = "kev " + ("decision (Mode B)" if d.get("purpose") == "decision" else "queue priority")
            else:
                if r["step"] == "timeline":
                    step_seconds[d.get("step_name")].append(d.get("duration_seconds") or 0)
                continue
            c = calls[key]
            c["calls"] += 1
            c["input_tokens"] += d.get("input_tokens") or 0
            c["output_tokens"] += d.get("output_tokens") or 0
            c["images"] += d.get("images") or 0
            c["retries"] += 1 if (d.get("attempt") or 1) > 1 or d.get("retried") else 0
            c["seconds"] += d.get("duration_seconds") or 0
        created = datetime.fromisoformat(next(x["created_at"] for x in apps if x["id"] == a))
        ready = [datetime.fromisoformat(r["created_at"]) for r in rows if r["step"] == "gatekeeper"]
        if ready:
            processing.append((min(ready) - created).total_seconds())
        # The worker's time on the application: until the queue-priority Kev request after step 9.
        busy = [datetime.fromisoformat(r["created_at"]) for r in rows if r["step"] in ("gatekeeper", "queue_priority")]
        if busy:
            app_rows.append({"application_id": a, "worker_seconds": round((max(busy) - created).total_seconds(), 3),
                             "kev_seconds": round(kev_s, 3)})
        done = [datetime.fromisoformat(r["created_at"]) for r in rows if r["step"] == "state"
                and r["action"].endswith("-> completed")]
        if done:
            full_case.append((max(done) - created).total_seconds())
        opened = [datetime.fromisoformat(r["created_at"]) for r in rows if r["action"] == "opened case"]
        decided = [datetime.fromisoformat(r["created_at"]) for r in rows if r["step"] == "officer_review"]
        if opened and decided:
            review.append((min(decided) - min(opened)).total_seconds())
    chat_calls = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    for r in per_app[None]:
        if r["actor"] == "model" and r["step"] == "assistant" and r["action"].startswith("llm call"):
            chat_calls["calls"] += 1
            chat_calls["input_tokens"] += r["details"].get("input_tokens") or 0
            chat_calls["output_tokens"] += r["details"].get("output_tokens") or 0
    n = len(ids) or 1
    per_application = {k: {kk: round(vv / n, 2) for kk, vv in v.items()} for k, v in calls.items()}
    tables = ["applications", "documents", "extracted_fields", "calculations", "flags", "risk_scores",
              "snapshots", "recommendations", "kev_judgments", "officer_reviews", "approvals", "outbox",
              "events", "audit_log"]
    rows_per_app = {}
    for t in tables:
        try:
            rows_per_app[t] = round(q(f"select count(*) n from {t}")[0]["n"] / n, 1)
        except sqlite3.OperationalError:
            pass
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    db_after = db.stat().st_size
    upload_bytes = sum(f.stat().st_size for f in (work / "uploads").rglob("*") if f.is_file())
    from loan_system import receiver
    from loan_system.receiver import client as receiver_client
    effects = Counter(r["kind"] for r in receiver.effects()["rows"])  # through its own interface
    receiver_client.dispose()

    prices = json.load(open(sorted((ROOT / "eval" / "prices").glob("prices_*.json"))[-1]))
    qp = [(p["input"], p["output"]) for p in prices["models"]["qwen3.5:35b"]["providers"]]
    kp = [(p["input"], p["output"]) for p in prices["models"]["kev-4b"]["providers"]]

    def price(tokens_in, tokens_out, plist):
        costs = [(tokens_in * i + tokens_out * o) / 1e6 for i, o in plist]
        return min(costs), max(costs)

    official = {k: v for k, v in per_application.items() if "chat" not in k}
    lo = hi = 0.0
    lines_cost = []
    for k, v in official.items():
        plist = kp if k.startswith("kev") else qp
        a, b = price(v["input_tokens"], v["output_tokens"], plist)
        lo, hi = lo + a, hi + b
        lines_cost.append((k, v, a, b))
    chat_q = len(chat) or 1
    chat_cost = price(chat_calls["input_tokens"] / chat_q, chat_calls["output_tokens"] / chat_q, qp)
    wage = prices["wage"]
    review_h = (med(review) or 0) / 3600
    result = {
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "applications": n,
        "completed": len(completed), "model_operations_per_application": per_application,
        "chat_per_question": {k: round(v / chat_q, 1) for k, v in chat_calls.items()},
        "chat_questions": chat, "step_seconds_median": {k: med(v) for k, v in step_seconds.items()},
        "per_application_rows": app_rows,
        "processing_seconds": {"median": med(processing), "slowest": max(processing) if processing else None},
        "full_case_seconds": {"median": med(full_case), "slowest": max(full_case) if full_case else None},
        "officer_review_seconds_test": {"median": med(review), "n": len(review)},
        "rows_per_application": rows_per_app,
        "database_bytes_per_application": round((db_after - db_before) / n),
        "upload_bytes_per_application": round(upload_bytes / n),
        "external_actions_per_application": {k: round(v / n, 2) for k, v in effects.items()},
        "cost_per_application_usd": {"official_low": round(lo, 6), "official_high": round(hi, 6),
                                     "chat_question_low": round(chat_cost[0], 6),
                                     "chat_question_high": round(chat_cost[1], 6),
                                     "officer_review_test": round(review_h * wage["median_hourly"], 4)},
        "monthly_usd": {name: {"applications": v, "low": round(lo * v, 2), "high": round(hi * v, 2)}
                        for name, v in VOLUMES.items()},
        "targets": {"processing_under_2_min": (max(processing) if processing else 1e9) < TARGET_PROCESSING_S,
                    "full_case_within_48_h": (max(full_case) if full_case else 1e9) < TARGET_FULL_CASE_H * 3600},
        "prices_file": str(sorted((ROOT / "eval" / "prices").glob("prices_*.json"))[-1].relative_to(ROOT)),
    }
    shutil.rmtree(work, ignore_errors=True)
    out = ROOT / "eval" / "results" / result["date"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "cost_model.json").write_text(json.dumps(result, indent=1, default=str))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("cost_model", out / "cost_model.json")
    except Exception:  # noqa: BLE001
        pass
    L = [f"# Measured quantities and cost model ({result['date']})", "",
         f"{n} sample applications through the inbox, the worker (Kev official, hybrid extraction), a "
         f"scripted officer approval on page 4, and the outbox; {len(completed)} completed.", "",
         "## Model operations per application", "",
         "| Operation | Calls | Input tokens | Output tokens | Images | Retries | Seconds | Price range (USD) |",
         "|---|---|---|---|---|---|---|---|"]
    for k, v, a, b in lines_cost:
        L.append(f"| {k} | {v['calls']} | {v['input_tokens']} | {v['output_tokens']} | {v['images']} | "
                 f"{v['retries']} | {v['seconds']} | {a:.6f} to {b:.6f} |")
    cq = result["chat_per_question"]
    L += [f"| chat assistant (per question) | {cq['calls']} | {cq['input_tokens']} | {cq['output_tokens']} | 0 | | | "
          f"{chat_cost[0]:.6f} to {chat_cost[1]:.6f} |", "",
          f"**Official model operations per completed application: ${lo:.6f} to ${hi:.6f}** at the "
          "published OpenRouter provider prices. Monthly:", ""]
    for name, v in result["monthly_usd"].items():
        L.append(f"- {v['applications']:,} applications ({name}): ${v['low']:.2f} to ${v['high']:.2f}")
    L += ["", "## Other measured quantities", "",
          f"- Processing time (submitted to recommendation ready): median {result['processing_seconds']['median']} s, "
          f"slowest {result['processing_seconds']['slowest']} s (target under 120 s: "
          f"{'met' if result['targets']['processing_under_2_min'] else 'not met'}).",
          f"- Full case (submitted to decision carried out) in this test: median {result['full_case_seconds']['median']} s "
          f"(target within 48 h: {'met' if result['targets']['full_case_within_48_h'] else 'not met'}; the officer "
          "was scripted, so this excludes real waiting time).",
          f"- Officer review time (opened case to decision, scripted officer, a **test measurement, not a production "
          f"figure**): median {result['officer_review_seconds_test']['median']} s, priced at the BLS median "
          f"${wage['median_hourly']}/h ({wage['as_of']}): ${result['cost_per_application_usd']['officer_review_test']}.",
          f"- Storage per application: {result['database_bytes_per_application']:,} bytes of database and "
          f"{result['upload_bytes_per_application']:,} bytes of uploaded documents; rows: "
          + ", ".join(f"{k} {v}" for k, v in rows_per_app.items()) + ".",
          "- External actions per application: " + ", ".join(f"{k} {v}" for k, v in
                                                            result["external_actions_per_application"].items()) + ".",
          "- Median seconds per step: " + ", ".join(f"{k} {v}" for k, v in result["step_seconds_median"].items()) + ".",
          "", f"Prices: `{result['prices_file']}` (sources and dates inside)."]
    (out / "cost_model.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()

"""Speed test, Kev vs Qwen (Part K, item 4): time only the decision step on the same snapshots.

    python eval/speed_test.py [--samples 20]

On a copy of loans.db: the 20 samples run through steps 1 to 6 and the snapshot (decision mode
kev; the decision results of that pass are not timed), then for each snapshot the decision step
is timed in both modes: Mode B (Kev 4B, Q1 to Q3 in one request) and Mode A (Qwen, one call with
the active model, LLM_MODEL_ACTIVE). One untimed warm-up call per model comes first, so model
loading isn't counted. H5's priority scoring (Kev, two questions) is timed per case too.
Writes eval/results/<date>/speed_test.md and .json.
"""
import argparse
import json
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def prepare_copy(workdir: Path) -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    real = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
    real_path = Path(real) if Path(real).is_absolute() else ROOT / real
    src = sqlite3.connect(f"file:{real_path}?mode=ro", uri=True)
    dst = sqlite3.connect(workdir / "speed.db")
    src.backup(dst)
    dst.close()
    src.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{(workdir / 'speed.db').as_posix()}"
    os.environ["UPLOADS_DIR"] = str(workdir / "uploads")
    os.environ["DECISION_MODE"] = "kev"


def stats(xs):
    return {"n": len(xs), "median": round(statistics.median(xs), 3) if xs else None,
            "slowest": round(max(xs), 3) if xs else None, "total": round(sum(xs), 3)}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--samples", type=int, default=20)
    p.add_argument("--out", default=str(ROOT / "eval" / "results"))
    args = p.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loan_speed_"))
    prepare_copy(work)
    sys.path.insert(0, str(ROOT))
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from loan_system import decision
    from loan_system import kev
    from loan_system import llm
    from loan_system.db import Application, AuditLog, get_engine
    from loan_system.risk_scorer import RiskScorer, latest_model_path
    from loan_system.snapshot import case_summary
    from loan_system.workflow import run_application

    engine = get_engine()
    scorer = RiskScorer(latest_model_path())
    key = json.load(open(ROOT / "samples" / "answer_key.json"))[:args.samples]
    model = llm.active_model()
    results, apps = [], []
    try:
        for k in key:
            files = {t: (k[t]["file"], (ROOT / "samples" / k[t]["file"]).read_bytes())
                     for t in ("pay_stub", "bank_statement")}
            r = run_application(dict(k["form"], full_name=k["full_name"]), files, engine=engine,
                                scorer=scorer, use_llm=llm.available())
            apps.append((k["sample_id"], r.application_id))
        with Session(engine) as s:
            snaps = {sid: s.get(Application, a).current_snapshot for sid, a in apps}
            snaps = {sid: (sn.hash, sn.data) for sid, sn in snaps.items()}
        # Untimed warm-ups (model loading is not counted).
        sid0, a0 = apps[0]
        with Session(engine) as s:
            decision.run_kev(s, a0, *snaps[sid0])
            decision.run_qwen(s, a0, *snaps[sid0], model=model)
            s.rollback()
        prio_q = {"conflict": {"type": "noul", "instructions": "Is the evidence in this case conflicting?"},
                  "delay_risk": {"type": "noul", "instructions": "Would delaying the review of this case risk an error?"}}
        for sid, a in apps:
            h, data = snaps[sid]
            row = {"sample": sid, "application_id": a}
            with Session(engine) as s:
                t0 = time.perf_counter()
                kb = decision.run_kev(s, a, h, data)
                row["kev_seconds"] = round(time.perf_counter() - t0, 3)
                row["kev_calls"] = 1 if kb.error is None else 0
                row["kev_recommendation"] = (kb.answer or {}).get("recommendation")
                row["kev_error"] = kb.error
                t0 = time.perf_counter()
                qa = decision.run_qwen(s, a, h, data, model=model)
                row["qwen_seconds"] = round(time.perf_counter() - t0, 3)
                row["qwen_calls"] = qa.attempts
                row["qwen_recommendation"] = (qa.answer or {}).get("recommendation")
                row["qwen_error"] = qa.error
                t0 = time.perf_counter()
                try:
                    kev.ask(s, application_id=a, snapshot_hash=h, purpose="priority",
                            state={"case": case_summary(data)}, questions=prio_q, step="queue_priority")
                    row["priority_seconds"] = round(time.perf_counter() - t0, 3)
                except kev.KevUnavailable as exc:
                    row["priority_seconds"], row["priority_error"] = None, str(exc)
                tokens = s.scalars(select(AuditLog).where(AuditLog.application_id == a,
                                                          AuditLog.step == "decision")).all()
                row["qwen_tokens"] = sum((t.details or {}).get("input_tokens") or 0
                                         for t in tokens if t.actor == "model")
                s.commit()
            results.append(row)
            print(f"{sid}: kev {row['kev_seconds']} s ({row['kev_recommendation']}), qwen "
                  f"{row['qwen_seconds']} s ({row['qwen_recommendation']}), priority "
                  f"{row.get('priority_seconds')} s", flush=True)
    finally:
        engine.dispose()
        shutil.rmtree(work, ignore_errors=True)
    kev_t = [r["kev_seconds"] for r in results if not r["kev_error"]]
    qwen_t = [r["qwen_seconds"] for r in results if not r["qwen_error"]]
    prio_t = [r["priority_seconds"] for r in results if r.get("priority_seconds") is not None]
    summary = {"kev": dict(stats(kev_t), calls=sum(r["kev_calls"] for r in results), model=kev.model_name()),
               "qwen": dict(stats(qwen_t), calls=sum(r["qwen_calls"] for r in results), model=model),
               "priority": stats(prio_t)}
    faster = None
    if kev_t and qwen_t:
        km, qm = summary["kev"]["median"], summary["qwen"]["median"]
        faster = "kev" if km < qm else "qwen"
        summary["verdict"] = (f"{'Kev' if faster == 'kev' else 'Qwen'} is faster: median "
                              f"{min(km, qm):.2f} s vs {max(km, qm):.2f} s per application, "
                              f"{max(km, qm) / min(km, qm):.1f} times faster.")
    summary["faster"] = faster
    agree = sum(r["kev_recommendation"] == r["qwen_recommendation"] for r in results
                if r["kev_recommendation"] and r["qwen_recommendation"])
    summary["agreement"] = f"{agree}/{len(results)}"
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = Path(args.out) / date
    out.mkdir(parents=True, exist_ok=True)
    (out / "speed_test.json").write_text(json.dumps({"date": date, "summary": summary, "cases": results},
                                                    indent=1, default=str))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("speed_test", out / "speed_test.json")
    except Exception:  # noqa: BLE001
        pass
    lines = [f"# Speed test: Kev vs Qwen, decision step only ({date})", "",
             f"Same {len(results)} snapshots; one untimed warm-up call per model first.", "",
             "| Mode | Model | Median s per application | Slowest s | Calls |", "|---|---|---|---|---|",
             f"| B (Kev, Q1 to Q3 in one request) | {summary['kev']['model']} | {summary['kev']['median']} | "
             f"{summary['kev']['slowest']} | {summary['kev']['calls']} |",
             f"| A (Qwen, one call on the case summary) | {model} | {summary['qwen']['median']} | "
             f"{summary['qwen']['slowest']} | {summary['qwen']['calls']} |", "",
             f"H5 priority scoring (Kev, 2 questions) per case: median {summary['priority']['median']} s, "
             f"slowest {summary['priority']['slowest']} s.", "",
             f"**{summary.get('verdict', 'No verdict: a mode failed.')}**", "",
             f"Recommendations agree on {summary['agreement']} snapshots.", "",
             "| Sample | Kev s | Kev rec | Qwen s | Qwen calls | Qwen rec | Priority s |", "|---|---|---|---|---|---|---|"]
    lines += [f"| {r['sample']} | {r['kev_seconds']} | {r['kev_recommendation']} | {r['qwen_seconds']} | "
              f"{r['qwen_calls']} | {r['qwen_recommendation']} | {r.get('priority_seconds')} |" for r in results]
    (out / "speed_test.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out / 'speed_test.md'}\n{summary.get('verdict')}")


if __name__ == "__main__":
    main()

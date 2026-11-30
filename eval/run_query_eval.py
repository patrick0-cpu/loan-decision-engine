"""query_data accuracy (Part I, Part K item 3): the 20 questions in eval/query_questions.json.

    python eval/run_query_eval.py

On a copy of loans.db with a few sample applications run through the workflow (so the system
tables have rows), each question goes to the chat assistant. The rows its query_data call
returned are compared with the expected rows from the question's plain SQL (group -> value,
values equal to 4 decimals). Writes eval/results/<date>/query_eval.md and .json.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def norm(v):
    return round(float(v), 4) if isinstance(v, (int, float)) else str(v)


def expected_rows(db: Path, sql: str) -> dict:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute(sql).fetchall()]
    c.close()
    return {(str(r["g"]),) if "g" in r else (): norm(r["value"]) for r in rows}


def got_rows(result: dict) -> dict:
    groups = result["spec"]["group_by"]
    return {tuple(str(r[g]) for g in groups): norm(r["value"]) for r in result["rows"]}


def same(exp: dict, got: dict) -> bool:
    if set(exp) != set(got):
        return False
    for k in exp:
        e, g = exp[k], got[k]
        if isinstance(e, float) != isinstance(g, float):
            return False  # for example a null value where a number was expected
        if isinstance(e, float) and abs(e - g) > 0.00051 * max(1, abs(e)):
            return False
        if not isinstance(e, float) and e != g:
            return False
    return True


def main():
    work = Path(tempfile.mkdtemp(prefix="loan_query_"))
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    real = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
    real = Path(real) if Path(real).is_absolute() else ROOT / real
    db = work / "query.db"
    src, dst = sqlite3.connect(f"file:{real}?mode=ro", uri=True), sqlite3.connect(db)
    src.backup(dst)
    dst.close()
    src.close()
    os.environ.update(DATABASE_URL=f"sqlite:///{db.as_posix()}", UPLOADS_DIR=str(work / "uploads"),
                      DECISION_MODE="kev")
    sys.path.insert(0, str(ROOT))
    from loan_system import llm
    from loan_system.assistant import ask
    from loan_system.db import get_engine
    from loan_system.risk_scorer import RiskScorer, latest_model_path
    from loan_system.workflow import run_application

    engine = get_engine()
    scorer = RiskScorer(latest_model_path())
    for k in json.load(open(ROOT / "samples" / "answer_key.json"))[:4]:
        files = {t: (k[t]["file"], (ROOT / "samples" / k[t]["file"]).read_bytes())
                 for t in ("pay_stub", "bank_statement")}
        run_application(dict(k["form"], full_name=k["full_name"]), files, engine=engine,
                        scorer=scorer, use_llm=False)
    questions = json.load(open(ROOT / "eval" / "query_questions.json"))["questions"]
    model = llm.active_model()
    results = []
    try:
        for q in questions:
            exp = expected_rows(db, q["expected_sql"])
            t0 = time.monotonic()
            try:
                a = ask(q["question"], [], engine=engine, scorer=scorer, model=model)
                error = None
            except Exception as exc:  # noqa: BLE001 - record and continue
                a, error = None, f"{type(exc).__name__}: {exc}"
            seconds = round(time.monotonic() - t0, 1)
            last = a.queries[-1] if a and a.queries else None
            got = got_rows(last) if last else {}
            ok = bool(last) and same(exp, got)
            results.append({"id": q["id"], "question": q["question"], "ok": ok, "seconds": seconds,
                            "reading": last["reading"] if last else None,
                            "spec": last["spec"] if last else None,
                            "expected": {" · ".join(k) or "(all)": v for k, v in exp.items()},
                            "got": {" · ".join(k) or "(all)": v for k, v in got.items()},
                            "tool_calls": [c["tool"] for c in a.tool_calls] if a else [],
                            "answer": a.text[:400] if a else None, "error": error,
                            "unsupported_numbers": a.unsupported_numbers if a else None})
            print(f"{q['id']} {'pass' if ok else 'FAIL'} ({seconds}s): {results[-1]['reading']}", flush=True)
    finally:
        engine.dispose()
        shutil.rmtree(work, ignore_errors=True)
    n_ok = sum(r["ok"] for r in results)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = ROOT / "eval" / "results" / date
    out.mkdir(parents=True, exist_ok=True)
    (out / "query_eval.json").write_text(json.dumps({"date": date, "model": model, "accuracy":
                                                    f"{n_ok}/{len(results)}", "results": results},
                                                   indent=1, default=str))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("query_eval", out / "query_eval.json")
    except Exception:  # noqa: BLE001
        pass
    lines = [f"# query_data accuracy ({date}, {model})", "",
             f"**{n_ok} of {len(results)} correct.** A question is correct when the rows its "
             "query_data call returned equal the expected rows from the question's SQL.", "",
             "| Id | Question | Read as | Result | Seconds |", "|---|---|---|---|---|"]
    lines += [f"| {r['id']} | {r['question']} | {r['reading'] or '(no query)'} | "
              f"{'pass' if r['ok'] else 'FAIL'} | {r['seconds']} |" for r in results]
    lines += ["", "## Failures", ""]
    for r in results:
        if not r["ok"]:
            lines += [f"### {r['id']}: {r['question']}", f"- Spec: `{json.dumps(r['spec'])}`",
                      f"- Expected: {r['expected']}", f"- Got: {r['got']}",
                      f"- Answer: {r['answer']}", f"- Error: {r['error']}", ""]
    (out / "query_eval.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{n_ok}/{len(results)} correct; wrote {out / 'query_eval.md'}")


if __name__ == "__main__":
    main()

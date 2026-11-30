"""Part K comparisons 1 and 2, on a copy of loans.db with the same inputs for each method.

    python eval/compare_m3.py [--only extraction|decision]

1. Extraction: every document of S01 to S25 read by the text layer (PDFs), by OCR, and by Qwen
   vision (all fields): field accuracy by method, seconds per document, and the share of
   documents that would need the officer with the chain alone (no_llm) and with the vision
   fallback (hybrid).
2. Decision modes: Mode A (Qwen, case summary), Mode B (Kev) and A-tools (the tool-calling
   Coordinator over the snapshot) on the same 20 snapshots (S01 to S20): agreement, planted
   mismatches marked, validation pass rate, seconds, tokens. The explanations are exported
   without labels (shuffled; the key in a separate file) for the team to rate blind.

Writes eval/results/<date>/compare_m3.md, .json, explanations_blind.csv and explanations_key.json.
"""
import argparse
import csv
import json
import os
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLANTED_OK = ("deny", "refer")  # a planted mismatch counts as caught when not recommended approve


def prepare_copy(work: Path) -> Path:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    real = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
    real = Path(real) if Path(real).is_absolute() else ROOT / real
    db = work / "compare.db"
    src, dst = sqlite3.connect(f"file:{real}?mode=ro", uri=True), sqlite3.connect(db)
    src.backup(dst)
    dst.close()
    src.close()
    os.environ.update(DATABASE_URL=f"sqlite:///{db.as_posix()}", UPLOADS_DIR=str(work / "uploads"),
                      DECISION_MODE="kev", EXTRACTION_MODE="hybrid")
    return db


def same(want, got) -> bool:
    if got is None:
        return False
    if isinstance(want, float):
        try:
            return abs(float(got) - want) < 0.005
        except ValueError:
            return False
    return str(got) == str(want)


def med(xs):
    return round(statistics.median(xs), 3) if xs else None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", choices=["extraction", "decision"])
    p.add_argument("--limit", type=int, help="first N samples only (a quick check)")
    args = p.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loan_compare_"))
    prepare_copy(work)
    sys.path.insert(0, str(ROOT))
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from loan_system import decision
    from loan_system import llm
    from loan_system.coordinator import coordinate
    from loan_system.db import Application, AuditLog, get_engine
    from loan_system.document_reader import FIELDS, validate, vision_read
    from loan_system.extraction import _read_lines, ocr_lines, page_pictures, parse, text_layer
    from loan_system.documents import read_bytes
    from loan_system.risk_scorer import RiskScorer, latest_model_path
    from loan_system.workflow import run_application

    engine = get_engine()
    scorer = RiskScorer(latest_model_path())
    keys = json.load(open(ROOT / "samples" / "answer_key.json"))
    keys += json.load(open(ROOT / "samples" / "answer_key_new.json"))["samples"]
    if args.limit:
        keys = keys[:args.limit]
    model = llm.active_model()
    llm_ok = llm.available()
    apps = {}
    report: dict = {"model": model, "llm_available": llm_ok}
    try:
        for k in (keys if args.only != "decision" else keys[:20]):
            files = {t: (k[t]["file"], (ROOT / "samples" / k[t]["file"]).read_bytes())
                     for t in ("pay_stub", "bank_statement")}
            r = run_application(dict(k["form"], full_name=k["full_name"]), files, engine=engine,
                                scorer=scorer, use_llm=llm_ok)
            apps[k["sample_id"]] = r.application_id
        kmap = {k["sample_id"]: k for k in keys}

        # ---------------------------------------------------------------- 1. extraction
        if args.only != "decision":
            rows = []
            with Session(engine) as s:
                for sid, a in apps.items():
                    app = s.get(Application, a)
                    for doc in sorted(app.documents, key=lambda d: d.id):
                        want = kmap[sid][doc.doc_type]["fields"]
                        data = read_bytes(doc)
                        entry = {"sample": sid, "doc_type": doc.doc_type, "file": doc.original_filename,
                                 "photo": doc.mime_type != "application/pdf"}
                        methods = (["text"] if doc.mime_type == "application/pdf" else []) + ["ocr"]
                        for m in methods:
                            t0 = time.perf_counter()
                            lines = text_layer(data) if m == "text" else ocr_lines(page_pictures(doc, data))
                            ex = validate(doc.doc_type, json.dumps(parse(doc.doc_type, lines)),
                                          doc.page_count or 1)
                            entry[f"{m}_seconds"] = round(time.perf_counter() - t0, 3)
                            entry[f"{m}_correct"] = sum(same(v, ex.values.get(f)) for f, v in want.items())
                            entry[f"{m}_failing"] = sum(bool(ex.problems.get(f)) for f in want)
                        if llm_ok:
                            t0 = time.perf_counter()
                            vex, _ = vision_read(s, doc, model)
                            entry["vision_seconds"] = round(time.perf_counter() - t0, 3)
                            entry["vision_correct"] = sum(same(v, vex.values.get(f)) for f, v in want.items())
                            entry["vision_failing"] = sum(bool(vex.problems.get(f)) for f in want)
                        entry["fields"] = len(want)
                        chain, _, _ = _read_lines(doc)
                        entry["chain_method"] = chain
                        entry["needs_officer_no_llm"] = entry[f"{chain}_failing"] > 0
                        # hybrid: the vision fallback runs on the failing fields
                        stored = {f.field_name: f for f in doc.latest_fields().values()}
                        entry["needs_officer_hybrid"] = any(stored[f].needs_review for f in want if f in stored)
                        entry["hybrid_correct"] = sum(same(v, stored[f].field_value) for f, v in want.items()
                                                      if f in stored)
                        rows.append(entry)
                        print(f"K1 {sid} {doc.doc_type}: " + ", ".join(
                            f"{m} {entry.get(m + '_correct')}/{entry['fields']} in {entry.get(m + '_seconds')} s"
                            for m in ("text", "ocr", "vision") if f"{m}_correct" in entry), flush=True)
                s.rollback()
            summ = {}
            for m in ("text", "ocr", "vision"):
                rs = [r for r in rows if f"{m}_correct" in r]
                if rs:
                    summ[m] = {"documents": len(rs), "fields_correct": sum(r[f"{m}_correct"] for r in rs),
                               "fields": sum(r["fields"] for r in rs),
                               "median_seconds": med([r[f"{m}_seconds"] for r in rs]),
                               "slowest_seconds": max(r[f"{m}_seconds"] for r in rs)}
            summ["chain_hybrid"] = {"documents": len(rows), "fields_correct": sum(r["hybrid_correct"] for r in rows),
                                    "fields": sum(r["fields"] for r in rows)}
            summ["share_needing_officer"] = {
                "no_llm": f"{sum(r['needs_officer_no_llm'] for r in rows)}/{len(rows)}",
                "hybrid": f"{sum(r['needs_officer_hybrid'] for r in rows)}/{len(rows)}"}
            report["extraction"] = {"summary": summ, "documents": rows}

        # ---------------------------------------------------------------- 2. decision modes
        if args.only != "extraction":
            drows, blind = [], []
            with Session(engine) as s:
                for k in keys[:20]:  # S01 to S20
                    sid, a = k["sample_id"], apps[k["sample_id"]]
                    app = s.get(Application, a)
                    h, data = app.current_snapshot.hash, app.current_snapshot.data
                    row = {"sample": sid, "planted": k["planted_mismatch"], "snapshot": h[:12]}
                    first_id = s.scalar(select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1)) or 0
                    for mode in ("B", "A", "A-tools"):
                        t0 = time.perf_counter()
                        if mode == "B":
                            res = decision.run_kev(s, a, h, data)
                            ans, fails, err = res.answer, res.failures, res.error
                        elif mode == "A":
                            res = decision.run_qwen(s, a, h, data, model=model)
                            ans, fails, err = res.answer, res.failures, res.error
                        else:
                            out = coordinate(s, app, scorer=scorer, model=model,
                                             validator=lambda an, tr: decision._validate(an, data, extra=tr))
                            ans, fails, err = (out.answer if isinstance(out.answer, dict) else None,
                                               out.failures, out.error)
                        row[f"{mode}_seconds"] = round(time.perf_counter() - t0, 2)
                        row[f"{mode}_rec"] = (ans or {}).get("recommendation")
                        row[f"{mode}_valid"] = None if ans is None else not fails
                        row[f"{mode}_error"] = err
                        s.flush()
                        audit = s.scalars(select(AuditLog).where(AuditLog.application_id == a,
                                                                 AuditLog.id > first_id)).all()
                        mine = [x for x in audit if (mode == "B" and x.actor == "kev") or
                                (mode == "A" and x.actor == "model" and "mode A" in x.action) or
                                (mode == "A-tools" and x.actor == "model" and "coordinator" in x.action)]
                        row[f"{mode}_calls"] = len(mine)
                        row[f"{mode}_input_tokens"] = sum((x.details or {}).get("input_tokens") or 0 for x in mine)
                        row[f"{mode}_output_tokens"] = sum((x.details or {}).get("output_tokens") or 0 for x in mine)
                        first_id = max([x.id for x in audit] + [first_id])
                        if ans and ans.get("explanation"):
                            blind.append({"sample": sid, "mode": mode, "explanation": ans["explanation"]})
                    drows.append(row)
                    print(f"K2 {sid}: B {row['B_rec']} ({row['B_seconds']} s), A {row['A_rec']} "
                          f"({row['A_seconds']} s), A-tools {row['A-tools_rec']} ({row['A-tools_seconds']} s)",
                          flush=True)
                s.commit()
            summ = {}
            for mode in ("B", "A", "A-tools"):
                ok = [r for r in drows if r[f"{mode}_rec"]]
                planted = [r for r in drows if r["planted"]]
                summ[mode] = {
                    "answers": len(ok), "valid": sum(bool(r[f"{mode}_valid"]) for r in drows),
                    "planted_caught": f"{sum(r[f'{mode}_rec'] in PLANTED_OK for r in planted)}/{len(planted)}",
                    "median_seconds": med([r[f"{mode}_seconds"] for r in drows]),
                    "slowest_seconds": max((r[f"{mode}_seconds"] for r in drows), default=None),
                    "calls": sum(r[f"{mode}_calls"] for r in drows),
                    "input_tokens": sum(r[f"{mode}_input_tokens"] for r in drows),
                    "output_tokens": sum(r[f"{mode}_output_tokens"] for r in drows),
                    "recommendations": {x: sum(r[f"{mode}_rec"] == x for r in drows)
                                        for x in ("approve", "deny", "refer")}}
            pairs = {}
            for x, y in (("B", "A"), ("B", "A-tools"), ("A", "A-tools")):
                both = [r for r in drows if r[f"{x}_rec"] and r[f"{y}_rec"]]
                pairs[f"{x} vs {y}"] = f"{sum(r[f'{x}_rec'] == r[f'{y}_rec'] for r in both)}/{len(both)}"
            summ["agreement"] = pairs
            report["decision"] = {"summary": summ, "cases": drows}
            rnd = random.Random(2026)
            rnd.shuffle(blind)
            for n, b in enumerate(blind, start=1):
                b["id"] = f"E{n:03d}"
            report["_blind"] = blind
    finally:
        engine.dispose()
        shutil.rmtree(work, ignore_errors=True)

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = ROOT / "eval" / "results" / date
    out.mkdir(parents=True, exist_ok=True)
    blind = report.pop("_blind", [])
    if blind:
        with open(out / "explanations_blind.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["id", "sample", "explanation", "clarity_1_to_5", "accuracy_1_to_5", "usefulness_1_to_5"])
            for b in blind:
                w.writerow([b["id"], b["sample"], b["explanation"], "", "", ""])
        (out / "explanations_key.json").write_text(json.dumps(
            {"note": "Which mode wrote each explanation. Open only after rating.",
             "key": {b["id"]: b["mode"] for b in blind}}, indent=1))
    old = json.loads((out / "compare_m3.json").read_text()) if (out / "compare_m3.json").exists() else {}
    old.update(report)
    (out / "compare_m3.json").write_text(json.dumps(old, indent=1, default=str))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("compare_m3", out / "compare_m3.json")
    except Exception:  # noqa: BLE001
        pass
    report = old
    lines = [f"# Phase 3 comparisons ({date})", "", f"LLM: `{report['model']}`; Kev: Kev 4B (local).", ""]
    if "extraction" in report:
        e = report["extraction"]["summary"]
        lines += ["## 1. Extraction: text and OCR vs Qwen vision", "",
                  "| Method | Documents | Fields correct | Median s per document | Slowest s |", "|---|---|---|---|---|"]
        for m, label in (("text", "Text layer (PDFs)"), ("ocr", "OCR (every document)"),
                         ("vision", "Qwen vision (every field)")):
            if m in e:
                lines.append(f"| {label} | {e[m]['documents']} | {e[m]['fields_correct']}/{e[m]['fields']} | "
                             f"{e[m]['median_seconds']} | {e[m]['slowest_seconds']} |")
        c = e["chain_hybrid"]
        lines += [f"| The chain as run (hybrid) | {c['documents']} | {c['fields_correct']}/{c['fields']} | | |", "",
                  f"Documents needing the officer: {e['share_needing_officer']['no_llm']} with the chain "
                  f"alone (`no_llm`), {e['share_needing_officer']['hybrid']} with the vision fallback (`hybrid`).", ""]
    if "decision" in report:
        d = report["decision"]["summary"]
        lines += ["## 2. Decision modes on the same 20 snapshots", "",
                  "| Mode | Answers | Validation passed | Planted mismatches not approved | Median s | Slowest s | Calls | Input tokens | Output tokens | approve / deny / refer |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for m, label in (("B", "B: Kev 4B"), ("A", "A: Qwen, case summary"), ("A-tools", "A-tools: Coordinator (evaluation only)")):
            x = d[m]
            r = x["recommendations"]
            lines.append(f"| {label} | {x['answers']}/{len(report['decision']['cases'])} | {x['valid']}/{len(report['decision']['cases'])} | {x['planted_caught']} | {x['median_seconds']} | "
                         f"{x['slowest_seconds']} | {x['calls']} | {x['input_tokens']} | {x['output_tokens']} | "
                         f"{r['approve']} / {r['deny']} / {r['refer']} |")
        lines += ["", "Agreement: " + "; ".join(f"{k} {v}" for k, v in d["agreement"].items()) + ".", "",
                  "Kev reports input tokens only (its output is scores, 0 tokens). Explanations for blind "
                  "rating: `explanations_blind.csv` (key in `explanations_key.json`).", "",
                  "| Sample | Planted | B | A | A-tools |", "|---|---|---|---|---|"]
        lines += [f"| {r['sample']} | {'yes' if r['planted'] else ''} | {r['B_rec']} | {r['A_rec']} | {r['A-tools_rec']} |"
                  for r in report["decision"]["cases"]]
    (out / "compare_m3.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out / 'compare_m3.md'}")


if __name__ == "__main__":
    main()

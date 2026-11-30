"""Time to first token on the school server, cold and warm, with the load time it reports.

    python eval/latency.py --model qwen3.5:35b --label before --no-keep-alive
    python eval/latency.py --model qwen3.5:35b --label after

The same method as the user's measurements (Appendix A of the phase spec): one streamed chat
request with a short prompt; time to first token (TTFB) is the time until the first chunk with
text, and the load time is the server's `load_duration`. "Cold" is the first request when the
model is not loaded (`/api/ps`); "warm" is the next one, right after. With `--warm-up` the
script first runs `llm.warm_up` (what run.py does at startup) and the first request is then
measured as "first after warm-up". `/api/ps` is read after each request, so the keep_alive the
server applied shows as the model's expiry time.

Every request writes an audit_log row to a copy of loans.db (rule 12). Results go to
eval/results/<date>/latency_<label>.json and are appended to latency.md.
"""
import argparse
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


def copy_db(work: Path) -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    real = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
    real = Path(real) if Path(real).is_absolute() else ROOT / real
    src, dst = sqlite3.connect(f"file:{real}?mode=ro", uri=True), sqlite3.connect(work / "loans.db")
    src.backup(dst)
    dst.close()
    src.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{(work / 'loans.db').as_posix()}"


def streamed(model: str, keep_alive) -> dict:
    """One streamed request; returns ttfb, total, load seconds."""
    from loan_system import llm
    cfg = llm.settings()
    payload = {"model": model, "stream": True, "think": False,
               "messages": [{"role": "user", "content": "Reply with one word: hello."}],
               "options": {"temperature": 0, "num_predict": 8}}
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    t0 = time.monotonic()
    ttfb, load, error = None, None, None
    try:
        with llm._school(cfg).post(f"{cfg['base_url']}/api/chat", json=payload, headers=llm._headers(cfg),
                                   stream=True, timeout=300) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if ttfb is None and (chunk.get("message") or {}).get("content"):
                    ttfb = time.monotonic() - t0
                if chunk.get("done"):
                    load = (chunk.get("load_duration") or 0) / 1e9
    except Exception as exc:  # noqa: BLE001 - recorded
        error = f"{type(exc).__name__}: {llm._clean(str(exc), cfg)[:200]}"
    total = time.monotonic() - t0
    llm._write_audit(None, None, "llm", "latency probe", {
        "model": model, "purpose": "latency probe", "images": 0, "keep_alive": keep_alive,
        "ttfb_seconds": ttfb and round(ttfb, 3), "load_seconds": load and round(load, 3),
        "duration_seconds": round(total, 3), **({"error": error} if error else {})})
    return {"ttfb": ttfb and round(ttfb, 3), "load": load and round(load, 3), "total": round(total, 3),
            "error": error}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", default="qwen3.5:35b")
    p.add_argument("--label", required=True)
    p.add_argument("--no-keep-alive", action="store_true", help="send no keep_alive (the code before Part A)")
    p.add_argument("--warm-up", action="store_true", help="warm the model first, as run.py does")
    p.add_argument("--require-cold", action="store_true", help="fail if the model is already loaded")
    args = p.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loan_latency_"))
    copy_db(work)
    sys.path.insert(0, str(ROOT))
    from loan_system import llm
    keep = None if args.no_keep_alive else llm.settings()["keep_alive"]
    out = {"model": args.model, "label": args.label, "keep_alive_sent": keep,
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    loaded = llm.is_loaded(args.model)
    out["loaded_before"] = loaded
    if args.require_cold and loaded:
        print("model already loaded: no cold measurement possible", flush=True)
        out["cold"] = None
    if args.warm_up:
        out["warm_up_seconds"] = round(llm.warm_up(args.model), 2)
        out["first_after_warm_up"] = streamed(args.model, keep)
    else:
        out["cold" if not loaded else "first_loaded"] = streamed(args.model, keep)
    out["ps_after_first"] = [m for m in llm.loaded_models() if m["name"] == args.model]
    out["warm"] = streamed(args.model, keep)
    out["ps_after_warm"] = [m for m in llm.loaded_models() if m["name"] == args.model]
    shutil.rmtree(work, ignore_errors=True)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    res = ROOT / "eval" / "results" / date
    res.mkdir(parents=True, exist_ok=True)
    (res / f"latency_{args.label}.json").write_text(json.dumps(out, indent=1))
    try:  # the result as an MLflow run when MLFLOW_ENABLED=true (never breaks the script)
        sys.path.insert(0, str(ROOT))
        from loan_system.tracing import log_result_file
        log_result_file("latency", res / f"latency_{args.label}.json")
    except Exception:  # noqa: BLE001
        pass
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()

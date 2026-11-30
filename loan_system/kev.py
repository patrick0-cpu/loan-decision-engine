"""Kev 4B, the local judgment model (llama.cpp at KEV_BASE_URL; rule 21: local only).

Request format, determined from the running service (no /openapi.json or /docs; /health answers
{"status": "ok"}; /v1/models lists ggml-org/Kev-4B-GGUF:Q8_0 with output modality "decisions"):

    POST /v1/systemone
    {"state": {...facts...},
     "questions": {name: {"type": "choice", "instructions": str, "criteria": {option: text}}
                         | {"type": "noul", "instructions": str}}}
    -> {"model": ..., "answers": {name: {"type": "choice", "choice": opt,
                                         "probabilities": {opt: p}, "confidence": c}
                                       | {"type": "noul", "noul": score 0..1}},
        "usage": {"input_tokens": n, "output_tokens": 0}}

Every request is bounded (timeout, one retry on a connection error or timeout) and logged: one
audit row per request (actor "kev") and one kev_judgments row per keyword. Kev never produces a
number that ends up in a calculation; its scores only order and annotate.
"""
import time
from typing import Any, Optional

import requests
from sqlalchemy import text
from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import KevJudgment, log

MAX_ATTEMPTS = 2


class KevUnavailable(RuntimeError):
    """Kev did not answer (down, timeout, or an error reply)."""


def base_url() -> str:
    return settings.get("KEV_BASE_URL").rstrip("/")


def available(timeout: float = 3) -> bool:
    try:
        return requests.get(base_url() + "/health", timeout=timeout).json().get("status") == "ok"
    except (requests.RequestException, ValueError):
        return False


def model_name() -> Optional[str]:
    try:
        data = requests.get(base_url() + "/v1/models", timeout=3).json()
        return (data.get("data") or [{}])[0].get("id")
    except (requests.RequestException, ValueError, IndexError):
        return None


def ask(session: Session, *, application_id: int, snapshot_hash: str, purpose: str, state: dict,
        questions: dict[str, dict], step: str) -> dict[str, Any]:
    """Send one request; store a kev_judgments row per keyword and an audit row. Returns
    {"answers": ..., "duration_seconds": ..., "input_tokens": ...}. Raises KevUnavailable."""
    from loan_system import tracing
    with tracing.span(f"kev: {purpose}", "LLM", **{"llm.model_name": "kev-4b", "purpose": purpose,
                                                  "keywords": list(questions),
                                                  "application_id": application_id}) as sp:
        out = _ask(session, application_id=application_id, snapshot_hash=snapshot_hash,
                   purpose=purpose, state=state, questions=questions, step=step, sp=sp)
        sp.set(duration_seconds=out["duration_seconds"],
               **{"llm.token_count.prompt": out["input_tokens"]})
        return out


def _ask(session, *, application_id, snapshot_hash, purpose, state, questions, step, sp):
    timeout = settings.number("KEV_TIMEOUT_SECONDS")
    from loan_system import guard
    body = {"state": state, "questions": questions}
    guard.capture("kev", body)
    error, data, started = None, None, time.monotonic()
    attempt = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            r = requests.post(base_url() + "/v1/systemone", json=body, timeout=timeout)
            if r.status_code != 200:
                error = f"HTTP {r.status_code}: {r.text[:300]}"
                break  # a request error is not fixed by sending it again
            data = r.json()
            error = None
            break
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        except ValueError as exc:
            error = f"invalid JSON reply: {exc}"
            break
    duration = round(time.monotonic() - started, 3)
    answers = (data or {}).get("answers") or {}
    if data is not None and not all(name in answers for name in questions):
        error = "reply is missing answers for: " + ", ".join(n for n in questions if n not in answers)
    usage = (data or {}).get("usage") or {}
    log(session, step, "kev", "kev request", application_id, purpose=purpose,
        model=(data or {}).get("model"), questions=len(questions), keywords=list(questions),
        input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
        duration_seconds=duration, attempt=attempt, snapshot_hash=snapshot_hash, error=error)
    if error:
        session.flush()
        sp.error(error)
        raise KevUnavailable(error)
    per = round(duration / max(len(questions), 1), 3)
    for name, q in questions.items():
        a = answers[name]
        if a.get("type") == "choice":
            for option, p in (a.get("probabilities") or {}).items():
                session.add(KevJudgment(
                    application_id=application_id, snapshot_hash=snapshot_hash, purpose=purpose,
                    keyword=f"{name}_{option}", question=q["instructions"],
                    options=list(q["criteria"]), scores=a, score=float(p), duration_seconds=per))
        else:
            value = a.get("noul", a.get("score"))
            session.add(KevJudgment(
                application_id=application_id, snapshot_hash=snapshot_hash, purpose=purpose,
                keyword=name, question=q["instructions"], options=None, scores=a,
                score=None if value is None else float(value), duration_seconds=per))
    session.flush()
    known = {r[0] for r in session.connection().execute(text(
        "SELECT name FROM pragma_table_info('kev_scores_wide')")).all()}
    if not set(stored(session, application_id, snapshot_hash)) <= known:
        refresh_wide_view(session.connection())  # a new keyword becomes a new column
    return {"answers": answers, "duration_seconds": duration,
            "input_tokens": usage.get("input_tokens")}


def stored(session: Session, application_id: int, snapshot_hash: str,
           purpose: Optional[str] = None) -> dict[str, float]:
    """The latest stored score per keyword for one snapshot (no Kev call)."""
    q = session.query(KevJudgment).filter(KevJudgment.application_id == application_id,
                                          KevJudgment.snapshot_hash == snapshot_hash)
    if purpose:
        q = q.filter(KevJudgment.purpose == purpose)
    out: dict[str, float] = {}
    for j in q.order_by(KevJudgment.id).all():
        if j.score is not None:
            out[j.keyword] = j.score
    return out


# ------------------------------------------------------------------ the wide view

def refresh_wide_view(conn) -> list[str]:
    """(Re)create the kev_scores_wide view: one row per application (its latest snapshot), one
    column per keyword seen so far. A new keyword becomes a new column; no table changes."""
    keywords = [r[0] for r in conn.execute(text(
        "SELECT DISTINCT keyword FROM kev_judgments ORDER BY keyword")).all()]
    cols = "".join(
        f",\n  (SELECT k.score FROM kev_judgments k WHERE k.application_id = l.application_id "
        f"AND k.snapshot_hash = l.hash AND k.keyword = '{kw.replace(chr(39), '')}' "
        f"ORDER BY k.id DESC LIMIT 1) AS \"{kw.replace(chr(34), '')}\"" for kw in keywords)
    conn.execute(text("DROP VIEW IF EXISTS kev_scores_wide"))
    conn.execute(text(
        "CREATE VIEW kev_scores_wide AS\n"
        "WITH l AS (SELECT s.application_id, s.hash FROM snapshots s WHERE s.rowid = "
        "(SELECT MAX(rowid) FROM snapshots s2 WHERE s2.application_id = s.application_id))\n"
        "SELECT l.application_id, l.hash AS snapshot_hash" + cols + "\nFROM l\n"
        "WHERE EXISTS (SELECT 1 FROM kev_judgments k WHERE k.application_id = l.application_id "
        "AND k.snapshot_hash = l.hash)"))
    return keywords


def wide_scores(engine) -> list[dict]:
    """Rows of kev_scores_wide (refreshed first, so new keywords show)."""
    with engine.begin() as conn:
        refresh_wide_view(conn)
        rows = conn.execute(text("SELECT * FROM kev_scores_wide")).mappings().all()
    return [dict(r) for r in rows]

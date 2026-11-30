"""The document check: d1 2B (local, D1_BASE_URL; rule 21) looks at every uploaded document, and
code confirms what it says (rule 25).

Request format, determined from the running service (like Kev's; no /openapi.json or /docs;
/v1/models lists LiquidAI/d1-2B-GGUF:Q8_0 with input modalities text, image, video and output
modality "decisions"):

    POST /v1/systemone
    {"state": "Uploaded as the pay stub for <full_name>.",
     "images": ["data:image/jpeg;base64,..."],
     "questions": {name: {"type": "choice", "instructions": str, "criteria": {option: text}}}}
    -> {"answers": {name: {"type": "choice", "choice": opt, "probabilities": {opt: p},
                           "confidence": c}}, "usage": {"input_tokens": n}}

One image per request: two images in one request exceed the server's batch (HTTP 500 "input is
too large to process"), so each page is asked separately and code combines the pages. Only
choice questions are used. Each request is bounded (timeout, one retry on a connection error)
and logged with an audit row (actor "d1"); the images are never logged.

Three questions per page: type (pay stub, bank statement, other document), name (shows the
applicant's name, another person's, or none) and quality (complete and readable, cut off, blurry
or unreadable, a page missing). A d1 answer counts only at or above DOC_CHECK_THRESHOLD.

Code confirms, after extraction and before the rules:
- DOCUMENT_TYPE_MISMATCH (critical): d1's type differs from the upload slot and the text or OCR
  parser found none of the slot's identifying fields (pay stub: gross pay, pay date; bank
  statement: statement period, opening and closing balance). The parser's own result is used,
  before any vision fallback, which could otherwise read pay-stub fields off another document.
- DOCUMENT_NAME_MISMATCH (critical): d1 says another person's name and the form's full_name isn't
  found in the document's text (case, spacing and punctuation ignored).
- DOCUMENT_UNREADABLE (warning): d1 says cut off, blurry or a page missing and at least one of the
  document's fields needs review after extraction; the flag says which ("pay stub: cut off").
- DOCUMENT_CHECK_DISAGREES (warning): d1 reports a problem code doesn't confirm, or code finds one
  d1 doesn't; the officer sees both. Missing fields on a document of the wrong type are explained
  by the type, so they don't count as a separate quality finding.
What code can't confirm is a warning for the officer, never a rejection. When d1 doesn't answer,
the check is skipped and logged; nothing else changes.
"""
import base64
import io
import re
import time
from typing import Any, Optional

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import Application, AuditLog, Document, Flag, log

MAX_ATTEMPTS = 2
SLOT_TEXT = {"pay_stub": "pay stub", "bank_statement": "bank statement"}
IDENTIFYING = {"pay_stub": ["gross_pay", "pay_date"],
               "bank_statement": ["statement_period_start", "statement_period_end",
                                  "opening_balance", "closing_balance"]}
QUALITY_TEXT = {"cut_off": "cut off", "blurry": "blurry or unreadable", "page_missing": "a page missing"}
CODES = ("DOCUMENT_TYPE_MISMATCH", "DOCUMENT_NAME_MISMATCH", "DOCUMENT_UNREADABLE",
         "DOCUMENT_CHECK_DISAGREES")


class D1Unavailable(RuntimeError):
    """d1 did not answer (down, timeout, or an error reply)."""


def base_url() -> str:
    return (settings.get("D1_BASE_URL") or "http://localhost:8080").rstrip("/")


def available(timeout: float = 3) -> bool:
    try:
        return requests.get(base_url() + "/health", timeout=timeout).json().get("status") == "ok"
    except (requests.RequestException, ValueError):
        return False


def threshold() -> float:
    return float(settings.get("DOC_CHECK_THRESHOLD") or 0.7)


def questions(full_name: str) -> dict:
    return {
        "type": {"type": "choice", "instructions": "What kind of document is this?",
                 "criteria": {"pay_stub": "a pay stub or earnings statement from an employer",
                              "bank_statement": "a bank account statement",
                              "other": "any other kind of document"}},
        "name": {"type": "choice", "instructions": "Whose name does the document show?",
                 "criteria": {"applicant": f"it shows the name {full_name}",
                              "other_person": "it shows another person's name",
                              "no_name": "it shows no person's name"}},
        "quality": {"type": "choice", "instructions": "Is the document complete and readable?",
                    "criteria": {"complete": "complete and readable",
                                 "cut_off": "part of the page is cut off",
                                 "blurry": "blurry or unreadable",
                                 "page_missing": "a page is missing"}},
    }


def page_images(doc: Document, data: bytes) -> list[str]:
    """Each page as a JPEG data URI: PDF pages rendered, photos as they are (resized to fit d1's
    batch)."""
    from PIL import Image
    if doc.mime_type == "application/pdf":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        try:
            pics = [p.render(scale=1.2).to_pil().convert("RGB") for p in pdf]
        finally:
            pdf.close()
    else:
        pics = [Image.open(io.BytesIO(data)).convert("RGB")]
    out = []
    for im in pics:
        im.thumbnail((1000, 1000))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        out.append("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
    return out


def ask_page(session: Session, doc: Document, page: int, image: str, full_name: str) -> dict:
    """One d1 request for one page. Logged (actor d1), never the image. Raises D1Unavailable."""
    from loan_system import tracing
    from loan_system import guard
    name = guard.clean(full_name)   # rule 27: the form's name only if the guard lets it through
    body = {"state": f"Uploaded as the {SLOT_TEXT[doc.doc_type]} for {name}.",
            "images": [image], "questions": questions(name)}
    guard.capture("d1", body)
    timeout = float(settings.get("D1_TIMEOUT_SECONDS") or 120)
    error, data, attempt = None, None, 0
    started = time.monotonic()
    with tracing.span("d1: document check", "LLM", **{"llm.model_name": "d1-2b", "document_id": doc.id,
                                                      "page": page, "application_id": doc.application_id}) as sp:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                r = requests.post(base_url() + "/v1/systemone", json=body, timeout=timeout)
                if r.status_code != 200:
                    error = f"HTTP {r.status_code}: {r.text[:300]}"
                    break
                data = r.json()
                error = None
                break
            except (requests.ConnectionError, requests.Timeout) as exc:
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
            except ValueError as exc:
                error = f"invalid JSON reply: {exc}"
                break
        answers = (data or {}).get("answers") or {}
        if data is not None and not all(k in answers for k in body["questions"]):
            error = "reply is missing answers"
        duration = round(time.monotonic() - started, 3)
        usage = (data or {}).get("usage") or {}
        compact = {k: {"choice": a.get("choice"), "probabilities": a.get("probabilities")}
                   for k, a in answers.items()}
        log(session, "document_check", "d1", "d1 request", doc.application_id, document_id=doc.id,
            doc_type=doc.doc_type, page=page, model=(data or {}).get("model"), answers=compact,
            input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
            duration_seconds=duration, attempt=attempt, error=error, images=1)
        sp.set(duration_seconds=duration, error=error)
    if error:
        raise D1Unavailable(error)
    return {"page": page, "seconds": duration, **compact}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


def name_found(full_name: str, text: str) -> bool:
    """The form's full name in the document's text, ignoring case, spacing and punctuation; a
    trailing note in parentheses ("(test T1)") may be absent."""
    t = _norm(text)
    if not t or not full_name:
        return False
    whole = _norm(full_name)
    base = _norm(re.sub(r"\([^)]*\)\s*$", "", full_name))
    return any(n and n in t for n in (whole, base))


def _parser_found(session: Session, doc: Document) -> list[str]:
    """The fields the text or OCR parser found, before any vision fallback (its audit row)."""
    rows = session.scalars(select(AuditLog).where(
        AuditLog.application_id == doc.application_id, AuditLog.step == "document_reader",
        AuditLog.action.like("read by %")).order_by(AuditLog.id.desc())).all()
    for r in rows:
        if (r.details or {}).get("document_id") == doc.id:
            return list((r.details or {}).get("found") or [])
    return []


def _combine(pages: list[dict], slot: str, thr: float) -> dict:
    """d1's per-page answers combined: type from page 1; another person's name if a page shows
    one and no page shows the applicant; quality: the first page with a problem."""
    first = pages[0]
    t_choice = first["type"]["choice"]
    t_p = (first["type"]["probabilities"] or {}).get(t_choice, 0)
    type_problem = t_choice != slot and t_p >= thr
    best = lambda q, opt: max(((p[q]["probabilities"] or {}).get(opt, 0) for p in pages), default=0)  # noqa: E731
    name_problem = best("name", "other_person") >= thr and best("name", "applicant") < thr
    quality = None
    for p in pages:
        c = p["quality"]["choice"]
        if c != "complete" and (p["quality"]["probabilities"] or {}).get(c, 0) >= thr:
            quality = {"page": p["page"], "issue": c, "score": round(p["quality"]["probabilities"][c], 3)}
            break
    return {"type": {"choice": t_choice, "score": round(t_p, 3), "problem": type_problem},
            "name": {"other_person": round(best("name", "other_person"), 3),
                     "applicant": round(best("name", "applicant"), 3), "problem": name_problem},
            "quality": {"problem": quality is not None, **(quality or {})}}


def check(session: Session, app: Application, full_name: str) -> dict:
    """Run d1 on every document, confirm with code, and add the flags (the caller commits).
    Returns a summary; {"skipped": reason} when d1 is unavailable."""
    from loan_system import extraction
    from loan_system.documents import read_bytes
    thr = threshold()
    if not available():
        log(session, "document_check", "code", "document check skipped", app.id,
            reason=f"d1 doesn't answer at {base_url()}")
        return {"skipped": "d1 unavailable"}
    summary = {}
    for doc in sorted(app.documents, key=lambda d: d.id):
        data = read_bytes(doc)
        try:
            pages = [ask_page(session, doc, i, img, full_name)
                     for i, img in enumerate(page_images(doc, data), start=1)]
        except D1Unavailable as exc:
            log(session, "document_check", "code", "document check skipped", app.id, document_id=doc.id,
                reason=f"d1 error: {exc}")
            summary[doc.doc_type] = {"skipped": str(exc)}
            continue
        d1 = _combine(pages, doc.doc_type, thr)
        found = _parser_found(session, doc)
        text = extraction.document_text(doc)
        fields = doc.latest_fields()
        review = sorted(n for n, f in fields.items() if f.needs_review and n != "transactions")
        code = {"type_problem": not any(n in found for n in IDENTIFYING[doc.doc_type]),
                "identifying_found": [n for n in IDENTIFYING[doc.doc_type] if n in found],
                "name_found": name_found(full_name, text), "text_chars": len(text),
                "fields_needing_review": review}
        code["name_problem"] = bool(text.strip()) and not code["name_found"]
        # Missing fields on a document of the wrong type are explained by the type.
        code["quality_problem"] = bool(review) and not code["type_problem"]
        slot = SLOT_TEXT[doc.doc_type]
        evidence = {"document_id": doc.id, "slot": doc.doc_type, "threshold": thr, "d1": d1,
                    "d1_pages": pages, "code": code}
        flags = []
        if d1["type"]["problem"] and code["type_problem"]:
            flags.append(("DOCUMENT_TYPE_MISMATCH", "critical",
                          f"{slot}: d1 reads it as {d1['type']['choice'].replace('_', ' ')} "
                          f"({d1['type']['score']}) and none of a {slot}'s identifying fields were found"))
        if d1["name"]["problem"] and code["name_problem"]:
            flags.append(("DOCUMENT_NAME_MISMATCH", "critical",
                          f"{slot}: d1 sees another person's name ({d1['name']['other_person']}) and "
                          f"\"{full_name}\" isn't in the document's text"))
        if d1["quality"]["problem"] and code["quality_problem"]:
            flags.append(("DOCUMENT_UNREADABLE", "warning",
                          f"{slot}: {QUALITY_TEXT[d1['quality']['issue']]} (d1 {d1['quality']['score']}, "
                          f"page {d1['quality']['page']}); fields needing review: {', '.join(review)}"))
        disagree = []
        for what, d, c in (("type", d1["type"]["problem"], code["type_problem"]),
                           ("name", d1["name"]["problem"], code["name_problem"]),
                           ("quality", d1["quality"]["problem"], code["quality_problem"])):
            if d != c:
                disagree.append(f"{what}: d1 {'reports a problem' if d else 'sees none'}, "
                                f"code {'finds one' if c else 'finds none'}")
        if disagree:
            flags.append(("DOCUMENT_CHECK_DISAGREES", "warning", f"{slot}: " + "; ".join(disagree)))
        for code_, severity, what in flags:
            session.add(Flag(application_id=app.id, code=code_, source="document", severity=severity,
                             evidence={**evidence, "finding": what}))
        log(session, "document_check", "code", "checked document", app.id, document_id=doc.id,
            slot=doc.doc_type, flags=[f[0] for f in flags], d1=d1, code=code,
            seconds=round(sum(p["seconds"] for p in pages), 3))
        summary[doc.doc_type] = {"flags": [f[0] for f in flags], "d1": d1, "code": code,
                                 "seconds": round(sum(p["seconds"] for p in pages), 3), "pages": len(pages)}
    return summary

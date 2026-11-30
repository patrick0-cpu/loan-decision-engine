"""The extraction chain (workflow steps 2 and 3), per document:

1. text layer (pdfplumber) -> parser;
2. no text layer (a scan or a photo): OCR (RapidOCR, local) -> parser;
3. required fields not found, or failing step 3: the fallback set by EXTRACTION_MODE:
   `hybrid` asks Qwen vision for those fields only; `no_llm` leaves them for the officer
   (needs_review).

The parser finds fields by their labels (several wordings per field) and by position (the value
to the right of or under its label; the employer or bank name as the largest heading), never by
fixed coordinates. Every value then goes through the same step 3 checks as the vision reply
(document_reader.validate), and extracted_fields.method records where each one came from:
text, ocr, vision, or officer (a correction on page 4).
"""
import io
import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from sqlalchemy.orm import Session

from loan_system import llm
from loan_system import settings
from loan_system.db import Document, ExtractedField, log
from loan_system.document_reader import FIELDS, PERIODS_PER_YEAR, Extraction, save_fields, validate, vision_read
from loan_system.documents import RENDER_SCALE, read_bytes

WATERMARK = "SAMPLE - NOT A REAL DOCUMENT"
MIN_TEXT_CHARS = 40  # a PDF page with less text than this is treated as a scan
OCR_MIN_SCORE = 0.5

# Field -> the labels it may be printed under, most specific first.
LABELS = {
    "employer": ["employer name", "employer", "company name", "company", "paid by"],
    "pay_period": ["pay frequency", "pay schedule", "payment frequency", "frequency", "paid"],
    "gross_pay": ["gross pay (this period)", "gross pay this period", "current gross pay",
                  "gross earnings", "total gross pay", "total gross", "gross pay", "gross"],
    "pay_date": ["pay date", "payment date", "date paid", "check date", "paid on"],
    "bank_name": ["bank name", "bank", "financial institution", "institution"],
    "statement_period": ["statement period", "statement dates", "period covered", "period"],
    "statement_period_start": ["period start", "start date", "statement from", "from"],
    "statement_period_end": ["period end", "end date", "statement to", "to"],
    "opening_balance": ["opening balance", "beginning balance", "starting balance",
                        "balance forward", "previous balance", "balance at start"],
    "closing_balance": ["closing balance", "ending balance", "new balance", "balance at end"],
    "total_deposits": ["total deposits", "deposits and credits", "total credits",
                       "deposits total", "sum of deposits", "deposits"],
}
PERIOD_WORDS = [("semi-monthly", "semimonthly"), ("semimonthly", "semimonthly"),
                ("twice a month", "semimonthly"), ("bi-weekly", "biweekly"),
                ("biweekly", "biweekly"), ("every two weeks", "biweekly"),
                ("every 2 weeks", "biweekly"), ("fortnightly", "biweekly"),
                ("weekly", "weekly"), ("every week", "weekly"), ("each week", "weekly"),
                ("monthly", "monthly"), ("once a month", "monthly"), ("every month", "monthly"),
                ("each month", "monthly")]
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
                                           "sep", "oct", "nov", "dec"])}
MONEY = re.compile(r"\(?-?\s?\$?\s?-?\d{1,3}(?:[,\s]\d{3})*(?:\.\d{2})\)?|\(?-?\$?-?\d+\.\d{2}\)?")
DATES = [
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), lambda m: date(int(m[3]), int(m[1]), int(m[2]))),
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), lambda m: date(int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b"),
     lambda m: date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2]))),
    (re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b"),
     lambda m: date(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1]))),
]


@dataclass
class Line:
    page: int
    text: str
    size: float     # font size (text layer) or box height (OCR): headings are larger
    top: float
    score: Optional[float] = None  # OCR confidence; None for the text layer


# ------------------------------------------------------------------ reading lines

def _clean(text: str) -> str:
    text = text.replace(WATERMARK, " ").replace("|", " ")
    text = re.sub(r"\bPage \d+ of \d+\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def text_layer(data: bytes) -> list[Line]:
    """Lines from the PDF's text layer: horizontal, dark characters only (the diagonal light-grey
    watermark is neither)."""
    import pdfplumber

    def keep(o) -> bool:
        if o.get("object_type") != "char":
            return True
        matrix = o.get("matrix") or (1, 0)
        color = o.get("non_stroking_color")
        light = isinstance(color, (tuple, list)) and color and all(
            isinstance(c, (int, float)) and c > 0.8 for c in color)
        return abs(matrix[1]) < 0.05 and not light

    out: list[Line] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for n, page in enumerate(pdf.pages, start=1):
            upright = page.filter(keep)
            words = upright.extract_words(extra_attrs=["size"], keep_blank_chars=False)
            rows: dict[int, list] = {}
            for w in words:
                rows.setdefault(round(w["top"] / 3), []).append(w)
            for key in sorted(rows):
                ws = sorted(rows[key], key=lambda w: w["x0"])
                text = _clean(" ".join(w["text"] for w in ws))
                if text:
                    out.append(Line(n, text, max(w["size"] for w in ws), ws[0]["top"]))
    return out


_ocr_engine = None


def _ocr():
    global _ocr_engine
    if _ocr_engine is None:
        import logging

        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        _ocr_engine = RapidOCR()  # models ship inside the package: nothing is downloaded
    return _ocr_engine


def page_pictures(doc: Document, data: bytes) -> list:
    from PIL import Image

    if doc.mime_type != "application/pdf":
        return [Image.open(io.BytesIO(data)).convert("RGB")]
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        return [p.render(scale=RENDER_SCALE).to_pil().convert("RGB") for p in pdf]
    finally:
        pdf.close()


def ocr_lines(pictures: list) -> list[Line]:
    """OCR boxes grouped into lines by their vertical centre, left to right. A photo taken at a
    slight angle is straightened first: box centres are rotated back by the boxes' median tilt,
    so a label and its value far to the right still land on the same line."""
    import math
    import statistics

    import numpy as np

    out: list[Line] = []
    for n, img in enumerate(pictures, start=1):
        result = _ocr()(np.array(img))
        boxes = []
        for box, txt, score in zip(result.boxes if result.boxes is not None else [],
                                   result.txts or [], result.scores or []):
            ys = [p[1] for p in box]
            height = max(ys) - min(ys)
            width = max(abs(box[1][0] - box[0][0]), 1)
            if score < OCR_MIN_SCORE or abs(box[1][1] - box[0][1]) > 0.25 * width:
                continue  # low confidence, or steeply rotated text (the diagonal watermark)
            boxes.append(((max(ys) + min(ys)) / 2, min(p[0] for p in box), height, txt, float(score),
                          math.atan2(box[1][1] - box[0][1], width)))
        if boxes:
            tilt = statistics.median(b[5] for b in boxes)
            c, s = math.cos(-tilt), math.sin(-tilt)
            boxes = [(b[1] * s + b[0] * c, b[1] * c - b[0] * s, *b[2:]) for b in boxes]
        boxes.sort()
        lines: list[list] = []
        for b in boxes:
            if lines and abs(b[0] - lines[-1][0][0]) < 0.5 * max(b[2], lines[-1][0][2]):
                lines[-1].append(b)
            else:
                lines.append([b])
        for group in lines:
            group.sort(key=lambda b: b[1])
            text = _clean(" ".join(b[3] for b in group))
            if text:
                out.append(Line(n, text, max(b[2] for b in group), group[0][0],
                                round(min(b[4] for b in group), 3)))
    return out


# ------------------------------------------------------------------ the parser

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace(":", " ")).strip()


def _labelled(lines: list[Line], labels: list[str]) -> Optional[tuple[str, Line]]:
    """The text printed after (or, if nothing follows, under) the first line that starts with
    one of the labels."""
    for i, line in enumerate(lines):
        low = _norm(line.text)
        for label in labels:
            if low.startswith(label) and (len(low) == len(label) or not low[len(label)].isalpha()):
                rest = line.text[len(_matched_prefix(line.text, label)):].strip(" :-\t")
                if rest:
                    return rest, line
                below = next((nxt for nxt in lines[i + 1:i + 2] if nxt.page == line.page), None)
                if below is not None:
                    return below.text, below
    return None


def _matched_prefix(text: str, label: str) -> str:
    """The part of `text` that matched `label` (labels are compared without colons and case)."""
    words, out, need = re.split(r"(\s+)", text), "", len(label.split())
    for w in words:
        out += w
        if len(_norm(out).split()) >= need and _norm(out).startswith(label):
            return out + (":" if text[len(out):].startswith(":") else "")
    return text


def _money(text: str) -> Optional[float]:
    m = MONEY.search(text)
    if not m:
        return None
    raw = m.group(0)
    negative = "-" in raw or raw.startswith("(")
    value = float(re.sub(r"[^\d.]", "", raw))
    return -value if negative else value


def _dates(text: str) -> list[date]:
    found = []
    for pattern, make in DATES:
        for m in pattern.finditer(text):
            try:
                found.append((m.start(), make(m)))
            except (ValueError, KeyError):
                continue
    return [d for _, d in sorted(found)]


def _period(text: str) -> Optional[str]:
    low = text.lower()
    return next((v for word, v in PERIOD_WORDS if word in low), None)


def _heading(lines: list[Line]) -> Optional[Line]:
    """The largest text on page 1 that isn't a label line or a number (the issuer's name)."""
    every = [lab for labs in LABELS.values() for lab in labs]
    title_words = ("statement", "earnings", "pay stub", "payslip", "account", "transactions")
    candidates = [ln for ln in lines if ln.page == 1 and not re.search(r"\d", ln.text)
                  and not any(_norm(ln.text).startswith(lab) for lab in every)
                  and not any(w in ln.text.lower() for w in title_words) and len(ln.text) > 3]
    return max(candidates, key=lambda ln: (ln.size, -ln.top), default=None)


def parse(doc_type: str, lines: list[Line]) -> dict:
    """{field: {value, page, confidence}}, the same shape as the vision reply."""
    out: dict = {}

    def put(name, value, line: Optional[Line]):
        out[name] = {"value": value, "page": line.page if line and value is not None else None,
                     "confidence": None if line is None or value is None else line.score}

    if doc_type == "pay_stub":
        hit = _labelled(lines, LABELS["employer"])
        line = hit[1] if hit else _heading(lines)
        put("employer", (hit[0] if hit else line.text if line else None), line)
        hit = _labelled(lines, LABELS["pay_period"])
        put("pay_period", _period(hit[0]) if hit else None, hit[1] if hit else None)
        hit = _labelled(lines, LABELS["gross_pay"])
        put("gross_pay", _money(hit[0]) if hit else None, hit[1] if hit else None)
        hit = _labelled(lines, LABELS["pay_date"])
        d = _dates(hit[0]) if hit else []
        put("pay_date", d[0].isoformat() if d else None, hit[1] if hit else None)
    else:
        hit = _labelled(lines, LABELS["bank_name"])
        line = hit[1] if hit else _heading(lines)
        put("bank_name", (hit[0] if hit else line.text if line else None), line)
        hit = _labelled(lines, LABELS["statement_period"])
        d = _dates(hit[0]) if hit else []
        if len(d) >= 2:
            put("statement_period_start", d[0].isoformat(), hit[1])
            put("statement_period_end", d[1].isoformat(), hit[1])
        else:
            for name in ("statement_period_start", "statement_period_end"):
                h = _labelled(lines, LABELS[name])
                dd = _dates(h[0]) if h else []
                put(name, dd[0].isoformat() if dd else None, h[1] if h else None)
        for name in ("opening_balance", "closing_balance", "total_deposits"):
            hit = _labelled(lines, LABELS[name])
            put(name, _money(hit[0]) if hit else None, hit[1] if hit else None)
    return out


CREDIT_WORDS = ("deposit", "payroll", "salary", "wages", "direct dep", "credit", "transfer in")


def transactions(lines: list[Line]) -> list[dict]:
    """Statement lines that start with a date and carry an amount: {date, description, amount,
    page}, deposits positive. Used by the consistency checks (deposit pattern, employer name)."""
    out = []
    for ln in lines:
        m = DATES[0][0].match(ln.text) or DATES[1][0].match(ln.text)
        amount = _money(ln.text[m.end():]) if m else None
        if not m or amount is None:
            continue
        d = _dates(ln.text[:m.end()])
        desc = MONEY.sub("", ln.text[m.end():]).replace("+", " ").strip(" -")
        sign = ln.text[m.end():].replace(" ", "")
        credit = "+" in sign or (amount > 0 and "-" not in sign
                                 and any(w in desc.lower() for w in CREDIT_WORDS))
        out.append({"date": d[0].isoformat() if d else None, "description": desc,
                    "amount": abs(amount) if credit else -abs(amount), "page": ln.page})
    return out


# ------------------------------------------------------------------ the chain

_TEXT: dict[int, str] = {}  # document id -> the text the parser read (this process only)
_LINES: dict[int, tuple[str, list]] = {}  # document id -> (method, lines), for the content guard


def document_lines(doc: Document) -> list:
    """The lines the parser read (text layer or OCR), kept from extraction in this process."""
    if doc.id not in _LINES:
        method, lines, _ = _read_lines(doc)
        _LINES[doc.id] = (method, lines)
    return _LINES[doc.id][1]


def read_method(doc: Document) -> str:
    document_lines(doc)
    return _LINES[doc.id][0]


def document_text(doc: Document) -> str:
    """The document's text as the parser read it (text layer or OCR), for the document check's
    name match. Kept from extraction in this process; read again otherwise."""
    if doc.id not in _TEXT:
        _TEXT[doc.id] = "\n".join(ln.text for ln in document_lines(doc))
    return _TEXT[doc.id]


def _read_lines(doc: Document) -> tuple[str, list[Line], int]:
    """(method, lines, page_count): the text layer if there is one, OCR otherwise."""
    data = read_bytes(doc)
    if doc.mime_type == "application/pdf":
        lines = text_layer(data)
        pages = doc.page_count or max([ln.page for ln in lines] or [1])
        per_page = {}
        for ln in lines:
            per_page[ln.page] = per_page.get(ln.page, 0) + len(ln.text)
        if lines and all(per_page.get(p, 0) >= MIN_TEXT_CHARS for p in range(1, pages + 1)):
            return "text", lines, pages
    pictures = page_pictures(doc, data)
    return "ocr", ocr_lines(pictures), len(pictures)


def extract_document(session: Session, doc: Document, model: Optional[str] = None,
                     mode: Optional[str] = None, use_llm: bool = True) -> Extraction:
    """Steps 2 and 3 for one document; saves its extracted_fields rows (caller commits)."""
    mode = mode or settings.get("EXTRACTION_MODE")
    t0 = time.monotonic()
    method, lines, pages = _read_lines(doc)
    _TEXT[doc.id] = "\n".join(ln.text for ln in lines)
    _LINES[doc.id] = (method, lines)
    reply = parse(doc.doc_type, lines)
    ex = validate(doc.doc_type, json.dumps(reply), pages)
    ex.document_id = doc.id
    methods = {name: method for name in FIELDS[doc.doc_type]}
    models = {name: f"parser:{method}" for name in FIELDS[doc.doc_type]}
    failing = [name for name, p in ex.problems.items() if p]
    log(session, "document_reader", "code", f"read by {'text layer' if method == 'text' else 'OCR'}",
        doc.application_id, document_id=doc.id, method=method, pages=pages, lines=len(lines),
        found=[n for n in FIELDS[doc.doc_type] if n not in failing], failing=failing,
        duration_seconds=round(time.monotonic() - t0, 3))

    if failing and mode == "hybrid" and use_llm:
        model = model or llm.active_model()
        t1 = time.monotonic()
        vex, vraw = vision_read(session, doc, model, only=failing)
        from loan_system import guard
        for name in failing:
            item = vraw.get(name) if isinstance(vraw.get(name), dict) else {}
            value = item.get("value")
            # The vision fallback's output goes through the content guard before it is stored.
            problems = guard.value_problems(value) if isinstance(value, str) else []
            if problems:
                log(session, "content_guard", "code", "vision output removed", doc.application_id,
                    document_id=doc.id, field=name, page=item.get("page"), problems=problems,
                    excerpt=guard.excerpt(value))
                value = None   # the field stays for the officer (needs review)
            reply[name] = {"value": value, "page": item.get("page"),
                           "confidence": item.get("confidence")}
            methods[name], models[name] = "vision", model
        merged = validate(doc.doc_type, json.dumps(reply), pages)
        merged.document_id, merged.error = doc.id, vex.error
        if vex.error:  # the LLM failed: the fields stay for the officer
            for name in failing:
                merged.problems[name] = (merged.problems.get(name) or []) + [
                    "the vision fallback failed: LLM error"]
        ex = merged
        log(session, "document_reader", "code", "vision fallback", doc.application_id,
            document_id=doc.id, fields=failing, error=vex.error,
            still_failing=[n for n in failing if ex.problems.get(n)],
            duration_seconds=round(time.monotonic() - t1, 3))
    elif failing:
        log(session, "document_reader", "code", "left for the officer", doc.application_id,
            document_id=doc.id, fields=failing,
            reason="EXTRACTION_MODE=no_llm" if mode != "hybrid" else "LLM unavailable")

    confidences = {name: (reply.get(name) or {}).get("confidence") for name in FIELDS[doc.doc_type]}
    save_fields(session, doc, ex, confidences, methods, models)
    if doc.doc_type == "bank_statement":
        # The statement's transaction lines, for the consistency checks (not a reviewed field).
        rows = transactions(lines)
        session.add(ExtractedField(document_id=doc.id, field_name="transactions",
                                   field_value=json.dumps(rows), source_page=None,
                                   extraction_model=f"parser:{method}", method=method,
                                   needs_review=False))
    return ex

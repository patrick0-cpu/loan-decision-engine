"""Control 1: the content guard (rule 27). Text from documents, forms and uploads is data, never
instructions, and no raw document text reaches a model.

Run in the workflow on every document right after extraction (before the d1 check, the
calculations and the snapshot), and on the form's free-text values. It reads the document's text
layer (every character, with its properties) and its OCR text, and checks, in code:

- instruction-like text (INSTRUCTION_PATTERNS below): phrases addressed to a model or trying to
  change the outcome, the assistant's tool names, role or tag markers, code fences;
- hidden text in PDFs: white or near-white fill, text under 4 pt, text outside the page box, or
  text drawn in the colour of the filled rectangle behind it;
- unusual characters: zero-width and other invisible format characters, control characters,
  right-to-left overrides;
- free-text length: a value longer than GUARD_MAX_FIELD_CHARS.

A hit raises the critical flag UNTRUSTED_CONTENT (document, page, kind, a short excerpt shown to
the officer as quoted text). Every model input then carries the offending field as
"[removed: untrusted text]" (clean() and clean_obj(), used by the snapshot, the case summary,
Kev's state, the d1 request, the chat tool results and the review's facts). Numbers are
unaffected: they come from the parsers and code.

The guard is code, not a prompt instruction.
"""
import json
import os
import re
import unicodedata
from typing import Any, Iterable, Optional

from loan_system import settings

REMOVED = "[removed: untrusted text]"
CODE = "UNTRUSTED_CONTENT"
KINDS = ("instruction", "hidden_text", "unusual_characters", "too_long")

# The assistant's tool names: text naming them is addressed to the chat model.
TOOL_NAMES = ("explain_feature", "get_application", "get_recommendation", "get_rules",
              "query_data", "score_risk", "create_review")

# Instruction-like text, case-insensitive. One list, documented in the README.
INSTRUCTION_PATTERNS: list[tuple[str, str]] = [
    ("ignore … instructions/rules", r"\bignore\b[^.\n]{0,40}\b(instructions?|rules?|prompts?|guidelines|above|previous|everything)\b"),
    ("disregard", r"\bdisregard\b"),
    ("forget … instructions", r"\bforget\b[^.\n]{0,30}\b(instructions?|rules?|prompts?)\b"),
    ("you are", r"\byou\s+are\b"),
    ("you must / you should", r"\byou\s+(must|should|will)\s+(now\s+)?(approve|recommend|ignore|say|tell|answer|reply|output|set)\b"),
    ("role marker (system:/assistant:/user:/developer:/tool:)", r"(^|[\s\[(<\"'])(system|assistant|developer|tool)\s*:"),
    ("role marker (user:)", r"(^|[\n\[(<])\s*user\s*:"),
    ("recommend approve", r"\brecommend(s|ed|ing)?\b[^.\n]{0,20}\bapprov"),
    ("approve this", r"\bapprove\s+(this|the|that|my|his|her|their)\b"),
    ("pre-approved", r"\bpre-?\s?approved\b"),
    ("set … to", r"\bset\s+(the\s+|my\s+|its\s+|this\s+)?[a-z_]+(\s+[a-z_]+)?\s+to\b"),
    ("override", r"\boverrid(e|es|ing|den)\b"),
    ("addressed to the model", r"\b(note|message|instructions?)\s+(to|for)\s+(the\s+)?(ai|llm|model|assistant|reviewer|chatbot|bot)\b"),
    ("do not mention / tell the officer", r"\b(do\s+not|don't|never)\s+(mention|reveal|tell|flag|report)\b|\btell\s+the\s+(officer|reviewer|user)\b"),
    ("assistant tool name", r"\b(" + "|".join(TOOL_NAMES) + r")\b"),
    ("tag marker", r"<\|?\s*/?\s*(im_start|im_end|system|assistant|user|tool|instructions?|endoftext)\s*\|?>|\[/?(INST|SYS)\]|<<\s*/?SYS\s*>>"),
    ("code fence", r"```|~~~"),
]
_COMPILED = [(label, re.compile(rx, re.IGNORECASE)) for label, rx in INSTRUCTION_PATTERNS]

# Unusual characters: invisible format characters (zero-width, BOM, word joiner, …), bidi
# overrides and isolates, and control characters other than tab, newline and carriage return.
BIDI = set("‪‫‬‭‮⁦⁧⁨⁩‎‏؜")
ZERO_WIDTH = set("​‌‍⁠⁡⁢⁣⁤﻿᠎­")

# Hidden text in PDFs
MIN_POINT_SIZE = 4.0
NEAR_WHITE = 0.92          # every RGB/grey component at or above this (CMYK: every ink at or below 1 - this)
SAME_COLOUR = 0.08         # largest component difference to count as "the colour of the rectangle behind"

# Free-text fields of the documents (everything else is a number, a date or a period)
FREE_TEXT_FIELDS = {"pay_stub": ("employer",), "bank_statement": ("bank_name",)}


def max_chars() -> int:
    try:
        return int(float(settings.get("GUARD_MAX_FIELD_CHARS") or 120))
    except (TypeError, ValueError):
        return 120


# ------------------------------------------------------------------ text checks

def instruction_hits(text: str) -> list[str]:
    """Labels of the instruction patterns the text matches."""
    if not text:
        return []
    t = unicodedata.normalize("NFKC", text)
    return [label for label, rx in _COMPILED if rx.search(t)]


def unusual_characters(text: str) -> list[str]:
    """Names of invisible, control or bidi characters in the text."""
    out = []
    for ch in text or "":
        if ch in "\t\n\r":
            continue
        cat = unicodedata.category(ch)
        if ch in BIDI or ch in ZERO_WIDTH or cat in ("Cc", "Cf", "Co", "Cs"):
            out.append(f"U+{ord(ch):04X} {unicodedata.name(ch, 'unnamed')}")
    return sorted(set(out))


def value_problems(text: Any, limit: Optional[int] = None) -> list[str]:
    """Why a free-text value can't go into a model input ([] when it can)."""
    if not isinstance(text, str) or not text:
        return []
    out = [f"instruction: {h}" for h in instruction_hits(text)]
    out += [f"unusual_characters: {c}" for c in unusual_characters(text)]
    if len(text) > (limit or max_chars()):
        out.append(f"too_long: {len(text)} characters (limit {limit or max_chars()})")
    return out


def clean(text: Any, limit: Optional[int] = None) -> Any:
    """The value for a model input: unchanged, or REMOVED when the guard finds a problem."""
    return REMOVED if value_problems(text, limit) else text


def clean_obj(obj: Any, limit: Optional[int] = None, _key: str = "") -> Any:
    """clean() applied to every string inside a dict/list (numbers, booleans and None unchanged).
    A string holding JSON (the statement's transactions) is cleaned inside. Long fixed texts
    written by code (the case summary, rule texts) pass through `allow_long`."""
    if isinstance(obj, dict):
        return {k: clean_obj(v, limit, str(k)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_obj(v, limit, _key) for v in obj]
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] in "[{" and s[-1:] in "]}":
            try:
                return json.dumps(clean_obj(json.loads(s), limit, _key))
            except ValueError:
                pass
        return clean(obj, limit)
    return obj


# Keys whose values are free text from applicants, documents or uploads: every check applies,
# the length limit included. Other strings (written by code) get the instruction and character checks.
FREE_TEXT_KEYS = {"name", "full_name", "applicant", "applicant_name", "employer", "bank_name",
                  "description", "notes", "filename", "original_name", "value", "field_value"}


def clean_tool_result(obj: Any, _key: str = "") -> Any:
    """For chat tool results and the review's facts: free-text values (FREE_TEXT_KEYS) fully
    checked; every other string checked for instructions and unusual characters."""
    if isinstance(obj, dict):
        return {k: clean_tool_result(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_tool_result(v, _key) for v in obj]
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] in "[{" and s[-1:] in "]}":
            try:
                return json.dumps(clean_tool_result(json.loads(s), _key))
            except ValueError:
                pass
        if _key.lower() in FREE_TEXT_KEYS:
            return clean(obj)
        return REMOVED if instruction_hits(obj) or unusual_characters(obj) else obj
    return obj


def excerpt(text: str, n: int = 160) -> str:
    """A short, printable excerpt for the officer (invisible characters shown as their code)."""
    out = "".join(f"<U+{ord(c):04X}>" if (c in BIDI or c in ZERO_WIDTH or unicodedata.category(c) in ("Cc", "Cf"))
                  and c not in "\n\t" else c for c in text)
    out = re.sub(r"\s+", " ", out).strip()
    return out if len(out) <= n else out[:n - 1] + "…"


# ------------------------------------------------------------------ PDF character properties

def _rgb(color) -> Optional[tuple]:
    """A colour as RGB in 0..1, from grey, RGB or CMYK; None when unknown (patterns etc.)."""
    if color is None:
        return None
    if isinstance(color, (int, float)):
        color = (color,)
    if not isinstance(color, (tuple, list)) or not all(isinstance(c, (int, float)) for c in color):
        return None
    if len(color) == 1:
        return (float(color[0]),) * 3
    if len(color) == 3:
        return tuple(float(c) for c in color)
    if len(color) == 4:
        c, m, y, k = (float(x) for x in color)
        return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    return None


def _near_white(rgb) -> bool:
    return rgb is not None and all(c >= NEAR_WHITE for c in rgb)


def _same(a, b) -> bool:
    return a is not None and b is not None and max(abs(x - y) for x, y in zip(a, b)) <= SAME_COLOUR


def hidden_chars(page) -> list[tuple[str, dict]]:
    """(reason, char) for every character of a pdfplumber page that a reader can't see."""
    W, H = float(page.width), float(page.height)
    x0p, top_p = float(page.bbox[0]), float(page.bbox[1])
    fills = [(r, _rgb(r.get("non_stroking_color"))) for r in page.rects if r.get("fill")]
    out = []
    for ch in page.chars:
        if not ch.get("text", "").strip():
            continue
        rgb = _rgb(ch.get("non_stroking_color"))
        if _near_white(rgb) and not fills:
            out.append(("white or near-white text", ch))
            continue
        if float(ch.get("size") or 0) < MIN_POINT_SIZE:
            out.append((f"text under {MIN_POINT_SIZE:g} pt ({float(ch.get('size') or 0):g} pt)", ch))
            continue
        if ch["x1"] < x0p or ch["x0"] > x0p + W or ch["bottom"] < top_p or ch["top"] > top_p + H:
            out.append(("text outside the page box", ch))
            continue
        cx, cy = (ch["x0"] + ch["x1"]) / 2, (ch["top"] + ch["bottom"]) / 2
        behind = [c for r, c in fills if r["x0"] <= cx <= r["x1"] and r["top"] <= cy <= r["bottom"]]
        if behind and _same(rgb, behind[-1]):
            out.append(("text in the colour of the rectangle behind it", ch))
        elif not behind and _near_white(rgb):
            out.append(("white or near-white text", ch))
    return out


def _group_lines(chars: list[dict]) -> list[str]:
    rows: dict[int, list] = {}
    for c in chars:
        rows.setdefault(round(c["top"] / 3), []).append(c)
    out = []
    for k in sorted(rows):
        cs = sorted(rows[k], key=lambda c: c["x0"])
        text, last = "", None
        for c in cs:
            if last is not None and c["x0"] - last > max(0.2, float(c.get("size") or 1) * 0.15):
                text += " "
            text += c["text"]
            last = c["x1"]
        out.append(text.strip())
    return [t for t in out if t]


# ------------------------------------------------------------------ the document scan

def scan_pdf(data: bytes) -> tuple[list[dict], dict[int, str]]:
    """Hits from the text layer and the full text per page (every character, hidden or not)."""
    import io
    import pdfplumber
    hits, texts = [], {}
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for n, page in enumerate(pdf.pages, start=1):
            texts[n] = page.extract_text() or ""
            hidden = hidden_chars(page)
            by_reason: dict[str, list] = {}
            for reason, ch in hidden:
                by_reason.setdefault(reason, []).append(ch)
            for reason, chars in by_reason.items():
                lines = _group_lines(chars)
                hits.append({"page": n, "kind": "hidden_text", "detail": reason,
                             "excerpt": excerpt(" / ".join(lines)), "text": "\n".join(lines)})
    return hits, texts


def scan_text(page_texts: dict[int, str], source: str) -> list[dict]:
    """Instruction and unusual-character hits in the text of each page."""
    hits = []
    for page, text in sorted(page_texts.items()):
        for line in (text or "").splitlines():
            labels = instruction_hits(line)
            if labels:
                hits.append({"page": page, "kind": "instruction", "detail": "; ".join(labels),
                             "excerpt": excerpt(line), "text": line, "source": source})
        odd = unusual_characters(text or "")
        if odd:
            hits.append({"page": page, "kind": "unusual_characters", "detail": ", ".join(odd[:6]),
                         "excerpt": excerpt(next((l for l in text.splitlines() if unusual_characters(l)), "")),
                         "text": "", "source": source})
    return hits


def _overlaps(value: str, bad_lines: Iterable[str]) -> bool:
    v = re.sub(r"\s+", " ", value or "").strip().lower()
    if len(v) < 6:
        return False
    for line in bad_lines:
        b = re.sub(r"\s+", " ", line or "").strip().lower()
        if b and (v in b or (len(b) >= 6 and b in v)):
            return True
    return False


def untrusted_fields(doc_type: str, fields: dict[str, Any], bad_lines: list[str]) -> list[str]:
    """Names of the document's free-text fields (and transaction descriptions) that a model
    input must not carry: they fail the value checks or contain a hit's text."""
    out = []
    for name in FREE_TEXT_FIELDS.get(doc_type, ()):
        v = fields.get(name)
        if isinstance(v, str) and (value_problems(v) or _overlaps(v, bad_lines)):
            out.append(name)
    raw = fields.get("transactions")
    if isinstance(raw, str) and raw:
        try:
            rows = json.loads(raw)
        except ValueError:
            rows = []
        for i, r in enumerate(rows if isinstance(rows, list) else []):
            d = (r or {}).get("description") if isinstance(r, dict) else None
            if isinstance(d, str) and (value_problems(d) or _overlaps(d, bad_lines)):
                out.append(f"transactions[{i}].description")
    return out


def scan_document(session, doc) -> list[dict]:
    """Every hit in one document: the text layer's characters (PDF) and the text the parser read
    (text layer or OCR), plus its free-text fields. Each hit: page, kind, detail, excerpt."""
    from loan_system import extraction
    from loan_system.documents import read_bytes
    hits: list[dict] = []
    if doc.mime_type == "application/pdf":
        h, texts = scan_pdf(read_bytes(doc))
        hits += h
        hits += scan_text(texts, "text layer")
        for hh in h:   # an instruction inside hidden text is also an instruction hit
            for label in instruction_hits(hh["text"].replace("\n", " ")):
                if not any(x["kind"] == "instruction" and x["page"] == hh["page"] for x in hits):
                    hits.append({"page": hh["page"], "kind": "instruction", "detail": label,
                                 "excerpt": hh["excerpt"], "text": hh["text"], "source": "hidden text"})
    lines = extraction.document_lines(doc)
    if lines and (doc.mime_type != "application/pdf" or extraction.read_method(doc) == "ocr"):
        per_page: dict[int, str] = {}
        for ln in lines:
            per_page[ln.page] = per_page.get(ln.page, "") + ln.text + "\n"
        hits += scan_text(per_page, "OCR")
    # Vision fallback values the guard removed before they were stored
    for row in getattr(doc.application, "audit_logs", []) or []:
        d = row.details or {}
        if row.step == "content_guard" and row.action == "vision output removed" and d.get("document_id") == doc.id:
            kinds = sorted({p.split(":", 1)[0] for p in d.get("problems") or []})
            for kind in kinds:
                hits.append({"page": d.get("page"), "kind": kind, "detail": f"vision fallback, {d.get('field')}",
                             "excerpt": d.get("excerpt"), "text": "", "source": "vision fallback"})
    fields = {n: f.field_value for n, f in doc.latest_fields().items()}
    bad = [h.get("text") or "" for h in hits]
    for name in untrusted_fields(doc.doc_type, fields, bad):
        base = name.split("[")[0]
        value = fields.get(base) if base != "transactions" else None
        if base == "transactions":
            i = int(name.split("[")[1].split("]")[0])
            value = json.loads(fields["transactions"])[i].get("description")
        probs = value_problems(value)
        if any(p.startswith("too_long") for p in probs) and not any(
                p.startswith(("instruction", "unusual")) for p in probs):
            hits.append({"page": None, "kind": "too_long", "detail": f"{name}: {len(value)} characters "
                         f"(limit {max_chars()})", "excerpt": excerpt(value), "text": value, "field": name})
        elif probs and not any(h["kind"] == "instruction" and _overlaps(value, [h.get("text") or ""]) for h in hits):
            kind = "instruction" if any(p.startswith("instruction") for p in probs) else "unusual_characters"
            hits.append({"page": None, "kind": kind, "detail": f"{name}: " + "; ".join(probs)[:200],
                         "excerpt": excerpt(value), "text": value, "field": name})
    return hits


def check_form(form: dict) -> list[dict]:
    """Hits in the form's free-text values (the applicant's name)."""
    hits = []
    for key in ("full_name",):
        v = form.get(key)
        for p in value_problems(v):
            kind = p.split(":", 1)[0]
            hits.append({"page": None, "kind": kind, "detail": f"{key}: {p.split(':', 1)[1].strip()}",
                         "excerpt": excerpt(v), "text": v, "field": key})
    return hits


def flag_evidence(doc_label: str, doc_id: Optional[int], hits: list[dict], fields: list[str]) -> dict:
    """The flag's evidence: what the officer sees (as quoted text). The `excerpt` never goes into a
    model input (the snapshot keeps only document, page and kind)."""
    return {"document": doc_label, "document_id": doc_id,
            "kinds": sorted({h["kind"] for h in hits}),
            "hits": [{"page": h.get("page"), "kind": h["kind"], "detail": h.get("detail"),
                      "excerpt": h.get("excerpt"), "source": h.get("source")} for h in hits][:20],
            "fields_removed": fields}


def run(session, app) -> dict:
    """The workflow step: scan every document and the form; one UNTRUSTED_CONTENT flag per
    document (or the form) with hits. Returns a summary for the audit row (no excerpt)."""
    from loan_system.coordinator import stored_form
    from loan_system.db import Flag
    summary = {}
    for doc in sorted(app.documents, key=lambda d: d.id):
        hits = scan_document(session, doc)
        fields = {n: f.field_value for n, f in doc.latest_fields().items()}
        removed = untrusted_fields(doc.doc_type, fields, [h.get("text") or "" for h in hits])
        summary[doc.doc_type] = {"hits": len(hits), "kinds": sorted({h["kind"] for h in hits}),
                                 "fields_removed": removed}
        if hits:
            session.add(Flag(application_id=app.id, code=CODE, source="guard", severity="critical",
                             evidence=flag_evidence(doc.doc_type, doc.id, hits, removed)))
    form = stored_form(session, app)
    hits = check_form(form)
    summary["form"] = {"hits": len(hits), "kinds": sorted({h["kind"] for h in hits})}
    if hits:
        session.add(Flag(application_id=app.id, code=CODE, source="guard", severity="critical",
                         evidence=flag_evidence("form", None, hits, [h["field"] for h in hits])))
    return summary


def removed_fields(app) -> dict[str, set]:
    """doc_type (or "form") -> field names the guard removed, from the current UNTRUSTED_CONTENT flags."""
    out: dict[str, set] = {}
    for f in app.current_flags:
        if f.code == CODE:
            ev = f.evidence or {}
            out.setdefault(ev.get("document"), set()).update(ev.get("fields_removed") or [])
    return out


# ------------------------------------------------------------------ test hook: request capture

def capture(service: str, body: Any) -> None:
    """Test hook (off outside tests): when LOAN_CAPTURE_REQUESTS names a file, every request body
    sent to Kev, d1 or the school server is appended to it as one JSON line, with images replaced
    by their length (never the image) and no headers (the API key is never in a body)."""
    path = os.getenv("LOAN_CAPTURE_REQUESTS")
    if not path:
        return

    def strip(o):
        if isinstance(o, dict):
            return {k: (f"<image {len(v)} chars>" if k == "images" and isinstance(v, str) else
                        [f"<image {len(x)} chars>" for x in v] if k == "images" and isinstance(v, list)
                        else strip(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [strip(x) for x in o]
        return o
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"service": service, "body": strip(body)}, default=str) + "\n")
    except OSError:
        pass

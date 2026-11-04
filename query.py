"""query_data: the chat assistant's data questions (rule 22: the model never writes SQL).

The model fills a JSON query spec whose fields are enums:

    {"source": "historical_loans", "metric": "default_rate", "metric_column": null,
     "group_by": ["loan_intent"], "filters": [{"column": "credit_score_band", "op": "eq",
     "value": "<500"}], "chart": "bar"}

Code checks the spec against the allowed sources and columns, builds parameterized SQL with
SQLAlchemy Core, and runs it on a read-only connection (SQLite mode=ro) with a row limit and a
time limit. Never queryable: document contents, file paths, audit details, secrets. Gender and
age are only group-by columns of historical_loans, and their groups are shown only with at
least 100 rows.
"""
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import (Integer, and_, case, cast, column, create_engine, func, literal_column,
                        select, table)

ROW_LIMIT = 200
TIME_LIMIT_SECONDS = 5
MIN_PROTECTED_GROUP = 100
PROTECTED = {"gender", "age_band"}
METRICS = ["count", "default_rate", "average", "sum", "min", "max", "share"]
OPS = ["eq", "ne", "gt", "ge", "lt", "le", "in"]
CHARTS = ["none", "bar", "line", "pie"]


def _bands(col, edges, labels):
    whens = [(col < e, lab) for e, lab in zip(edges, labels[:-1])]
    return case(*whens, else_=labels[-1])


def _historical_columns():
    t = column
    lti = t("loan_amnt") / func.nullif(t("person_income"), 0)
    return {
        "loan_intent": t("loan_intent"),
        "home_ownership": t("person_home_ownership"),
        "education": t("person_education"),
        "previous_default_on_file": t("previous_loan_defaults_on_file"),
        "loan_status": t("loan_status"),
        "credit_score": t("credit_score"),
        "credit_score_band": _bands(t("credit_score"), [500, 550, 600, 650, 700, 750],
                                    ["<500", "500-549", "550-599", "600-649", "650-699",
                                     "700-749", "750+"]),
        "person_income": t("person_income"),
        "loan_amnt": t("loan_amnt"),
        "loan_int_rate": t("loan_int_rate"),
        "loan_to_income_band": _bands(lti, [0.10, 0.20, 0.25, 0.30],
                                      ["<0.10", "0.10-0.20", "0.20-0.25", "0.25-0.30", "0.30+"]),
        "employment_band": _bands(t("person_emp_exp"), [1, 3, 5, 10, 20],
                                  ["<1", "1-2", "3-4", "5-9", "10-19", "20+"]),
        "gender": t("person_gender"),
        "age_band": _bands(t("person_age"), [25, 35, 50], ["<25", "25-34", "35-49", "50+"]),
    }


def _cols(*names):
    return {n: column(n) for n in names}


# source -> (table name, {name: expression}, numeric columns, description)
SOURCES: dict[str, tuple[str, dict, set, str]] = {
    "historical_loans": ("historical_loans", _historical_columns(),
                         {"credit_score", "person_income", "loan_amnt", "loan_int_rate",
                          "loan_status"}, "the 45,000 historical loans (loan_status 1 = default)"),
    "applications": ("applications", _cols("status", "loan_intent", "loan_amount", "interest_rate",
                                           "term_months", "current_step"),
                     {"loan_amount", "interest_rate", "term_months"}, "loan applications in the system"),
    "recommendations": ("recommendations", _cols("recommendation", "mode", "official",
                                                 "passed_validation", "marked_for_additional_review",
                                                 "confidence"),
                        {"confidence"}, "recommendation records (official and shadow)"),
    "flags": ("flags", _cols("code", "source", "severity"), set(), "rule, consistency and pattern flags"),
    "officer_reviews": ("officer_reviews", _cols("decision", "role"), set(), "officer decisions"),
    "approvals": ("approvals", _cols("action", "target", "decision", "role"), set(), "approvals of external actions"),
    "outbox": ("outbox", _cols("action", "target", "status", "attempts", "lookups"),
               {"attempts", "lookups"}, "external actions and their status"),
    "risk_scores": ("risk_scores", _cols("model_version", "default_probability"),
                    {"default_probability"}, "stored risk scores"),
    "audit_log": ("audit_log", _cols("step", "actor", "action"), set(),
                  "the audit log (step, actor, action only; no details)"),
}
ALL_COLUMNS = sorted({c for _, cols, _, _ in SOURCES.values() for c in cols})


def spec_schema() -> dict:
    """The JSON schema the model fills (every field an enum)."""
    return {"type": "object", "properties": {
        "source": {"type": "string", "enum": list(SOURCES)},
        "metric": {"type": "string", "enum": METRICS},
        "metric_column": {"type": ["string", "null"], "enum": ALL_COLUMNS + [None]},
        "group_by": {"type": "array", "items": {"type": "string", "enum": ALL_COLUMNS}, "maxItems": 2},
        "filters": {"type": "array", "items": {"type": "object", "properties": {
            "column": {"type": "string", "enum": ALL_COLUMNS},
            "op": {"type": "string", "enum": OPS},
            "value": {"type": ["string", "number", "boolean", "array"]}},
            "required": ["column", "op", "value"]}},
        "chart": {"type": "string", "enum": CHARTS}},
        "required": ["source", "metric", "group_by", "filters", "chart"]}


CATEGORY_VALUES = {  # historical_loans categories, as stored (exact spelling and case)
    "loan_intent": ["DEBTCONSOLIDATION", "EDUCATION", "HOMEIMPROVEMENT", "MEDICAL", "PERSONAL", "VENTURE"],
    "home_ownership": ["MORTGAGE", "OTHER", "OWN", "RENT"],
    "education": ["Associate", "Bachelor", "Doctorate", "High School", "Master"],
    "previous_default_on_file": ["No", "Yes"],
    "credit_score_band": ["<500", "500-549", "550-599", "600-649", "650-699", "700-749", "750+"],
    "loan_to_income_band": ["<0.10", "0.10-0.20", "0.20-0.25", "0.25-0.30", "0.30+"],
    "employment_band": ["<1", "1-2", "3-4", "5-9", "10-19", "20+"],
    "loan_status": [0, 1],
}


def describe() -> str:
    """The allowed sources and columns, for the tool description, with the exact values of the
    category columns."""
    sources = "; ".join(f"{s}: {d} (columns {', '.join(cols)})" for s, (_, cols, _, d) in SOURCES.items())
    values = "; ".join(f"{c}: {', '.join(map(str, v))}" for c, v in CATEGORY_VALUES.items())
    return f"{sources}. Exact values of the historical_loans categories (case matters): {values}"


class QueryError(ValueError):
    pass


def check(spec: dict) -> dict:
    """Validate a spec; returns the cleaned spec or raises QueryError with a fixable message."""
    if not isinstance(spec, dict):
        raise QueryError("the query spec must be an object")
    source = spec.get("source")
    if source not in SOURCES:
        raise QueryError(f"source must be one of {', '.join(SOURCES)}")
    _, cols, numeric, _ = SOURCES[source]
    metric = spec.get("metric") or "count"
    if metric not in METRICS:
        raise QueryError(f"metric must be one of {', '.join(METRICS)}")
    mcol = spec.get("metric_column")
    if metric in ("average", "sum", "min", "max"):
        if mcol not in numeric:
            raise QueryError(f"{metric} needs a numeric metric_column of {source}: {', '.join(sorted(numeric)) or 'none'}")
    if metric == "default_rate" and source != "historical_loans":
        raise QueryError("default_rate exists only for historical_loans")
    group_by = list(spec.get("group_by") or [])[:2]
    bad = [g for g in group_by if g not in cols]
    if bad:
        raise QueryError(f"group_by columns not in {source}: {', '.join(bad)}")
    filters = list(spec.get("filters") or [])
    for f in filters:
        if not isinstance(f, dict) or f.get("column") not in cols or f.get("op") not in OPS:
            raise QueryError(f"each filter needs a column of {source} and an op in {', '.join(OPS)}")
        if f["column"] in PROTECTED:
            raise QueryError("gender and age can only be group_by columns (aggregates), never filters")
        if f["op"] == "in" and not isinstance(f.get("value"), list):
            raise QueryError("op 'in' needs a list value")
    if metric in ("share",) and not group_by:
        raise QueryError("share needs a group_by column")
    chart = spec.get("chart") if spec.get("chart") in CHARTS else "none"
    return {"source": source, "metric": metric, "metric_column": mcol, "group_by": group_by,
            "filters": filters, "chart": chart}


def build(spec: dict):
    """Parameterized SQL (SQLAlchemy Core) for a checked spec."""
    name, cols, _, _ = SOURCES[spec["source"]]
    t = table(name)
    groups = [cols[g].label(g) for g in spec["group_by"]]
    m = spec["metric"]
    n = func.count().label("n")
    if m == "count" or m == "share":
        value = func.count().label("value")
    elif m == "default_rate":
        value = func.round(func.avg(cast(cols["loan_status"], Integer)), 4).label("value")
    else:
        fn = {"average": func.avg, "sum": func.sum, "min": func.min, "max": func.max}[m]
        value = func.round(fn(cols[spec["metric_column"]]), 4).label("value")
    conds = []
    for f in spec["filters"]:
        c, v = cols[f["column"]], f["value"]
        conds.append({"eq": lambda: c == v, "ne": lambda: c != v, "gt": lambda: c > v,
                      "ge": lambda: c >= v, "lt": lambda: c < v, "le": lambda: c <= v,
                      "in": lambda: c.in_(v)}[f["op"]]())
    q = select(*groups, value, n).select_from(t)
    if conds:
        q = q.where(and_(*conds))
    if groups:
        q = q.group_by(*[literal_column(g) for g in spec["group_by"]]).order_by(
            *[literal_column(g) for g in spec["group_by"]])
        if PROTECTED & set(spec["group_by"]):
            q = q.having(func.count() >= MIN_PROTECTED_GROUP)
    return q.limit(ROW_LIMIT)


def read_only_engine(path: Optional[Path] = None):
    if path is None:
        from dotenv import load_dotenv
        from db import PROJECT_ROOT
        load_dotenv(PROJECT_ROOT / ".env")
        url = os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", "")
        path = Path(url) if Path(url).is_absolute() else PROJECT_ROOT / url

    def connect():
        c = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=5)
        deadline = time.monotonic() + TIME_LIMIT_SECONDS
        c.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        return c
    return create_engine("sqlite://", creator=connect)


def reading(spec: dict) -> str:
    """How the question was read, in words."""
    m = spec["metric"]
    what = {"count": "number of rows", "default_rate": "default rate", "share": "share of rows",
            "average": f"average {spec['metric_column']}", "sum": f"total {spec['metric_column']}",
            "min": f"lowest {spec['metric_column']}", "max": f"highest {spec['metric_column']}"}[m]
    out = f"{what} in {spec['source']}"
    if spec["group_by"]:
        out += " by " + " and ".join(spec["group_by"])
    if spec["filters"]:
        out += ", where " + " and ".join(f"{f['column']} {f['op']} {f['value']}" for f in spec["filters"])
    return out


def run(spec: dict, engine=None) -> dict[str, Any]:
    """Check, build and run a spec. Returns {reading, spec, columns, rows, chart, note} or
    {error} (a fixable message for the model)."""
    try:
        spec = check(spec)
    except QueryError as exc:
        return {"error": str(exc)}
    q = build(spec)
    engine = engine or read_only_engine()
    try:
        with engine.connect() as c:
            result = c.execute(q)
            cols = list(result.keys())
            rows = [dict(zip(cols, r)) for r in result.fetchall()]
    except Exception as exc:  # noqa: BLE001 - time limit or a missing table
        return {"error": f"the query could not run: {str(exc)[:200]}"}
    if spec["metric"] == "share":
        total = sum(r["value"] for r in rows) or 1
        for r in rows:
            r["value"] = round(r["value"] / total, 4)
    out = {"reading": reading(spec), "spec": spec, "columns": cols, "rows": rows,
           "chart": spec["chart"], "row_limit_reached": len(rows) >= ROW_LIMIT}
    if spec["filters"] and (not rows or all(not r.get("n") for r in rows)):
        hints = {f["column"]: CATEGORY_VALUES[f["column"]] for f in spec["filters"]
                 if f["column"] in CATEGORY_VALUES}
        if hints:
            out["note"] = ("No rows matched. The filter values must be spelled exactly as stored: "
                           + "; ".join(f"{c}: {', '.join(map(str, v))}" for c, v in hints.items()))
    if PROTECTED & set(spec["group_by"]):
        out["note"] = (f"Gender and age appear only as aggregates over groups of at least "
                       f"{MIN_PROTECTED_GROUP}; the risk model and Kev never use them.")
    return out

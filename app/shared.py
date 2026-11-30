"""Helpers shared by the dashboard pages: cached resources, labels, charts, and the application view."""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "app") not in sys.path:   # bulk_tab and other app modules, from any page
    sys.path.insert(0, str(ROOT / "app"))

from typing import Optional

import pandas as pd  # noqa: E402
import math  # noqa: E402

import plotly.graph_objects as go  # noqa: E402
from plotly.subplots import make_subplots  # noqa: E402
import streamlit as st  # noqa: E402

from loan_system.db import Application, get_engine, load_historical  # noqa: E402
from loan_system.risk_scorer import RiskScorer, latest_model_path  # noqa: E402

# Chart colors (validated reference palette). Risk direction uses the blue <-> red diverging pair.
SERIES_1 = "#2a78d6"   # blue
SERIES_2 = "#eb6834"   # orange
RISK_UP = "#e34948"    # red: raises default risk
RISK_DOWN = "#2a78d6"  # blue: lowers default risk
REFERENCE_LINE = "#898781"
NEUTRAL_MID = "#f0efec"  # grey midpoint of the blue <-> red diverging scale
TOTAL_BAR = "#52514e"   # baseline and final score in the waterfall

FEATURE_LABELS = {
    "person_education": "Education",
    "person_income": "Income",
    "person_emp_exp": "Employment experience",
    "person_home_ownership": "Home ownership",
    "loan_amnt": "Loan amount",
    "loan_intent": "Loan intent",
    "loan_int_rate": "Interest rate",
    "loan_percent_income": "Loan-to-income",
    "cb_person_cred_hist_length": "Credit history length",
    "credit_score": "Credit score",
}
CALC_LABELS = {
    "loan_to_income": "Loan-to-income",
    "monthly_payment": "Monthly payment",
    "payment_to_income": "Payment-to-income",
}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def term_label(term: str) -> str:
    """'person_income & loan_amnt' -> 'Income × Loan amount'."""
    return " × ".join(FEATURE_LABELS.get(part.strip(), part.strip()) for part in term.split("&"))


@st.cache_resource
def engine():
    e = get_engine()
    import os
    from sqlalchemy.orm import Session as _Session
    from loan_system.db import log as _log
    with _Session(e) as s:  # a dashboard start is recorded, so run timelines show restarts
        _log(s, "dashboard", "code", "dashboard started", None, pid=os.getpid())
        s.commit()
    return e


@st.cache_data(show_spinner="Loading historical loans...")
def historical(clean: bool) -> pd.DataFrame:
    return load_historical(engine(), clean=clean)


@st.cache_resource(show_spinner="Loading the risk model...")
def _load_scorer(path: str, check_features: bool = True) -> RiskScorer:
    return RiskScorer(path, check_features=check_features)


def scorer() -> RiskScorer | None:
    """The newest trained model, or None if none exists. A newly trained model is picked up
    automatically because the cache is keyed by the model path."""
    try:
        path = latest_model_path()
    except FileNotFoundError:
        return None
    return _load_scorer(str(path))


def baseline_log_odds(model_version: str) -> float | None:
    """The intercept of the model that produced a stored score (risk_scores keeps only the
    contributions). None if that model file is no longer in models/."""
    path = latest_model_path().parent / f"{model_version}.pkl"
    if not path.exists():
        return None
    # Older models (other feature lists) are loaded only to read their baseline.
    return _load_scorer(str(path), check_features=False).baseline_log_odds


@st.cache_data(ttl=60, show_spinner=False)
def llm_status() -> tuple[bool, str]:
    """(server reachable, active model name), rechecked at most once a minute."""
    from loan_system import llm

    return llm.available(), llm.active_model()


def no_model_warning():
    st.warning("No trained model yet. Run `python scripts/train_ebm.py --check`, then "
               "`python scripts/train_ebm.py --target-means default`, and reload this page.")


def latest(rows):
    return max(rows, key=lambda r: r.id) if rows else None


def style_bars(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(height=height, barcornerradius=4, bargap=0.35, showlegend=False,
                      margin=dict(l=10, r=30, t=30, b=10))
    fig.update_xaxes(showgrid=True, zeroline=False)
    fig.update_yaxes(showgrid=False)
    return fig


def contribution_chart(contributions: dict[str, float], top: int = 10) -> go.Figure:
    """Horizontal bars of the largest contributions; the remaining terms are combined into one."""
    items = sorted(contributions.items(), key=lambda kv: abs(kv[1]), reverse=True)
    rows = [(term_label(k), v) for k, v in items[:top]]
    rest = items[top:]
    if rest:
        rows.append((f"{len(rest)} other terms combined", sum(v for _, v in rest)))
    rows.reverse()  # largest at the top

    fig = go.Figure(go.Bar(
        x=[v for _, v in rows], y=[name for name, _ in rows], orientation="h",
        marker_color=[RISK_UP if v > 0 else RISK_DOWN for _, v in rows],
        text=[f"{v:+.2f}" for _, v in rows], textposition="outside", cliponaxis=False,
        hovertemplate="%{y}<br>%{x:+.4f} log-odds<extra></extra>"))
    fig.add_vline(x=0, line_width=1, line_color=REFERENCE_LINE)
    fig.update_xaxes(title="Contribution to the log-odds of default")
    return style_bars(fig, height=40 * len(rows) + 90)


def waterfall_rows(baseline: float, contributions: dict[str, float],
                   top: int = 10) -> tuple[list[tuple[str, float]], float]:
    """Steps from the baseline log-odds to the applicant's score: the `top` largest contributions
    (by size), then the rest combined. Returns (steps, total); total = baseline + every step."""
    items = sorted(contributions.items(), key=lambda kv: abs(kv[1]), reverse=True)
    steps = [(term_label(k), v) for k, v in items[:top]]
    rest = items[top:]
    if rest:
        steps.append((f"{len(rest)} other terms combined", sum(v for _, v in rest)))
    return steps, baseline + sum(v for _, v in steps)


def waterfall_chart(baseline: float, contributions: dict[str, float], top: int = 10) -> go.Figure:
    """Baseline -> each contribution -> final log-odds, labelled with the probability."""
    steps, total = waterfall_rows(baseline, contributions, top)
    probability = 1 / (1 + math.exp(-total))
    labels = ["Baseline (average applicant)"] + [n for n, _ in steps] + ["Applicant's score"]
    values = [baseline] + [v for _, v in steps] + [total]
    text = ([f"{baseline:+.2f}"] + [f"{v:+.2f}" for _, v in steps]
            + [f"{total:+.2f} = {format_probability(probability)}"])
    fig = go.Figure(go.Waterfall(
        orientation="h", y=labels, x=values, text=text, textposition="outside",
        measure=["absolute"] + ["relative"] * len(steps) + ["total"],
        increasing=dict(marker=dict(color=RISK_UP)), decreasing=dict(marker=dict(color=RISK_DOWN)),
        totals=dict(marker=dict(color=TOTAL_BAR)), cliponaxis=False,
        connector=dict(line=dict(color=REFERENCE_LINE, width=1, dash="dot")),
        hovertemplate="%{y}<br>%{x:+.4f} log-odds<extra></extra>"))
    running, ends = baseline, [0.0, baseline]
    for _, v in steps:
        running += v
        ends.append(running)
    lo, hi = min(ends), max(ends)
    pad = (hi - lo) * 0.22 or 1
    fig.add_vline(x=0, line_width=1, line_color=REFERENCE_LINE)
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_xaxes(title="Log-odds of default (0 = 50% probability)", showgrid=True,
                     zeroline=False, range=[lo - pad, hi + pad])
    fig.update_layout(height=44 * len(labels) + 90, showlegend=False,
                      margin=dict(l=10, r=110, t=20, b=10))
    return fig


def shape_chart(shape: dict, label: str) -> go.Figure:
    """Contribution vs feature value with its uncertainty band, and the data density below."""
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22],
                        vertical_spacing=0.04)
    dens_x, dens_n = shape["density"]["x"], shape["density"]["count"]
    if shape["type"] == "numeric":
        x = shape["x"] + [shape["x_max"]]  # step function: each value holds until the next edge

        def ext(values):
            return values + [values[-1]]

        fig.add_trace(go.Scatter(x=x, y=ext(shape["upper"]), mode="lines", line_shape="hv",
                                 line=dict(width=0), hoverinfo="skip"), 1, 1)
        fig.add_trace(go.Scatter(x=x, y=ext(shape["lower"]), mode="lines", line_shape="hv",
                                 line=dict(width=0), fill="tonexty",
                                 fillcolor="rgba(42,120,214,0.18)", hoverinfo="skip"), 1, 1)
        fig.add_trace(go.Scatter(x=x, y=ext(shape["contribution"]), mode="lines",
                                 line_shape="hv", line=dict(color=SERIES_1, width=2),
                                 hovertemplate=label + " from %{x:,.4g}<br>"
                                               "%{y:+.3f} log-odds<extra></extra>"), 1, 1)
        if len(dens_x) == len(dens_n) + 1:  # density names are bin edges
            mids = [(a + b) / 2 for a, b in zip(dens_x[:-1], dens_x[1:])]
            widths = [(b - a) * 0.95 for a, b in zip(dens_x[:-1], dens_x[1:])]
        else:
            mids, widths = dens_x, None
        fig.add_trace(go.Bar(x=mids, y=dens_n, width=widths, marker_color=REFERENCE_LINE,
                             hovertemplate="around %{x:,.4g}<br>%{y:,} loans<extra></extra>"),
                      2, 1)
        # Long right tails (income, loan amount) squash the chart, so start zoomed on the bulk
        # of the data (up to the 99th percentile); the toolbar's autoscale shows the full range.
        hi = shape.get("view_max") or shape["x_max"]
        fig.update_xaxes(range=[shape["x"][0], hi])
        fig.update_xaxes(title=label, row=2, col=1)
    else:
        c = shape["contribution"]
        fig.add_trace(go.Bar(
            x=shape["x"], y=c, marker_color=[RISK_UP if v > 0 else RISK_DOWN for v in c],
            error_y=dict(type="data", symmetric=False, color=REFERENCE_LINE,
                         array=[u - v for u, v in zip(shape["upper"], c)],
                         arrayminus=[v - lo for v, lo in zip(c, shape["lower"])]),
            text=[f"{v:+.2f}" for v in c], textposition="outside", cliponaxis=False,
            hovertemplate="%{x}<br>%{y:+.3f} log-odds<extra></extra>"), 1, 1)
        fig.add_trace(go.Bar(x=dens_x, y=dens_n, marker_color=REFERENCE_LINE,
                             hovertemplate="%{x}<br>%{y:,} loans<extra></extra>"), 2, 1)
        fig.update_xaxes(title=label, row=2, col=1)
    fig.add_hline(y=0, line_width=1, line_color=REFERENCE_LINE, row=1, col=1)
    fig.update_yaxes(title="Contribution (log-odds)", row=1, col=1)
    fig.update_yaxes(title="Loans", row=2, col=1)
    fig.update_layout(height=470, showlegend=False, barcornerradius=3, bargap=0.25,
                      margin=dict(l=10, r=10, t=20, b=10))
    return fig


def _axis_labels(values) -> list[str]:
    return [v if isinstance(v, str) else f"{v:,.4g}" for v in values]


def pair_heatmap(shape: dict) -> go.Figure:
    """Grid of an interaction term's contribution (log-odds), diverging around zero."""
    a, b = shape["features"]
    grid = shape["contribution"]  # [x index][y index]
    z = [[grid[i][j] for i in range(len(grid))] for j in range(len(grid[0]))]
    limit = max(abs(v) for row in grid for v in row) or 1
    fig = go.Figure(go.Heatmap(
        x=_axis_labels(shape["x"]), y=_axis_labels(shape["y"]), z=z, zmid=0, zmin=-limit,
        zmax=limit, colorscale=[[0, RISK_DOWN], [0.5, NEUTRAL_MID], [1, RISK_UP]],
        xgap=1, ygap=1, colorbar=dict(title="log-odds"),
        hovertemplate=term_label(a) + " %{x}<br>" + term_label(b) + " %{y}<br>"
                      "%{z:+.3f} log-odds<extra></extra>"))
    def title(feature, values):
        numeric = any(not isinstance(v, str) for v in values)
        return term_label(feature) + (" (bin start)" if numeric else "")

    fig.update_xaxes(title=title(a, shape["x"]), type="category")
    fig.update_yaxes(title=title(b, shape["y"]), type="category")
    fig.update_layout(height=480, margin=dict(l=10, r=10, t=20, b=10))
    return fig


def show_flag(flag):
    evidence = dict(flag.evidence)
    if flag.code == "UNTRUSTED_CONTENT":
        # The quoted evidence is shown as plain text (st.text / st.code), never as markdown or HTML.
        st.error(f"**CRITICAL: UNTRUSTED_CONTENT** in the {evidence.get('document', '?').replace('_', ' ')} "
                 f"({', '.join(evidence.get('kinds') or [])}). The text was kept out of every model input"
                 + (f"; fields removed: {', '.join(evidence['fields_removed'])}" if evidence.get("fields_removed") else "")
                 + ".", icon="🛑")
        for h in evidence.get("hits") or []:
            st.text(f"page {h.get('page') or '-'} · {h.get('kind')} · {h.get('detail') or ''}"
                    + (f" · from {h['source']}" if h.get("source") else ""))
            st.code(h.get("excerpt") or "", language=None)
        return
    if flag.source == "pattern":
        cited = "; ".join(f"{c['document']} · {c['field']} = {c['value']}"
                          for c in evidence.get("cited", []))
        text = (f"**{flag.severity.upper()} (pattern review): {flag.code}**. "
                f"{evidence.get('description', '')}  \nEvidence checked by code: {cited}")
    else:
        value, limit = evidence.pop("value", None), evidence.pop("limit", None)
        extra = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in evidence.items())
        text = f"**{flag.severity.upper()}: {flag.code}**. Value {value}, limit {limit}"
        text += f" ({extra})" if extra else ""
    if flag.severity == "critical":
        st.error(text, icon="🛑")
    elif flag.severity == "warning":
        st.warning(text, icon="⚠️")
    else:
        st.info(text, icon="ℹ️")


def format_probability(p) -> str:
    """Display only: a fitted model is never certain, so extremes show as bounds. Stored values
    are unchanged."""
    if p is None:
        return ""
    if p > 0.99:
        return "above 99%"
    if p < 0.01:
        return "below 1%"
    return f"{p:.1%}"


def format_calc(metric: str, value) -> str:
    if value is None:
        return "n/a"
    return f"{value:,.2f}" if metric == "monthly_payment" else f"{value:.4f} ({value:.1%})"


def other_applications(app: Application) -> pd.DataFrame:
    """The applicant's other applications (earlier ones first) with their outcome."""
    rows = []
    for other in sorted(app.applicant.applications, key=lambda a: a.id):
        if other.id == app.id:
            continue
        review = latest(other.officer_reviews)
        score = other.current_risk_score
        rows.append({
            "Application": other.id,
            "When": "earlier" if other.id < app.id else "later",
            "Submitted (UTC)": other.created_at.strftime("%Y-%m-%d %H:%M"),
            "Loan amount": f"{other.loan_amount:,.0f}",
            "Intent": other.loan_intent,
            "Default probability": format_probability(score.default_probability) if score else "",
            "Status": other.status,
            "Officer decision": (f"{review.decision} by {review.officer_name} "
                                 f"({review.decided_at:%Y-%m-%d})") if review else "none yet",
        })
    return pd.DataFrame(rows)


def applicable_rule(flag) -> str:
    """The rule behind a flag, with its limit (D3)."""
    from loan_system import consistency
    from loan_system.calculations import RULES
    texts = {
        "INCOME_MISSING": "Income must be greater than 0.",
        "PAYMENT_TO_INCOME_HIGH": f"Payment-to-income must be below {RULES['max_payment_to_income']} "
                                  "(36-month term assumed).",
        "LOAN_TO_INCOME_HIGH": f"Loan-to-income must be below {RULES['max_loan_to_income']}.",
        "CREDIT_SCORE_BELOW_MINIMUM": f"Credit score must be at least {RULES['min_credit_score']}.",
        "PREVIOUS_DEFAULT_ON_FILE": "A previous default on file always goes to the officer.",
        "RATIO_INCONSISTENT": "Stated loan-to-income must match the calculated one within "
                              f"{RULES['loan_percent_income_tolerance']}.",
        "INCOME_MISMATCH": "Documented income must be within "
                           f"{RULES['max_income_mismatch']:.0%} of stated income.",
        "DEPOSITS_INCOME_INCONSISTENT": "Payroll deposits per month must be between "
                                        f"{consistency.DEPOSITS_TO_STATED_RANGE[0]:.0%} and "
                                        f"{consistency.DEPOSITS_TO_STATED_RANGE[1]:.0%} of stated "
                                        "monthly income (deposits are net pay).",
        "PAY_FREQUENCY_INCONSISTENT": "The number of payroll deposits must fit the pay stub's pay "
                                      "frequency over the statement period.",
        "EMPLOYER_NAME_INCONSISTENT": "An employer named in the deposits must match the pay "
                                      "stub's employer.",
        "DOCUMENT_TYPE_MISMATCH": "Each upload slot must hold that kind of document: d1 read another "
                                  "type, and the parser found none of the slot's identifying fields "
                                  "(confirmed by code).",
        "DOCUMENT_NAME_MISMATCH": "The documents must be the applicant's: d1 saw another person's name, "
                                  "and the form's name isn't in the document's text (confirmed by code).",
        "DOCUMENT_UNREADABLE": "A document must be complete and readable: d1 saw it cut off, blurry or "
                               "missing a page, and fields still need review after extraction.",
        "DOCUMENT_CHECK_DISAGREES": "d1 and code disagree about a document; the officer checks it "
                                    "(both findings are shown). Never a rejection.",
        "UNTRUSTED_CONTENT": "Text in a document or the form looks like an instruction to the system, is "
                             "hidden (white, tiny, off the page or the colour of its background), uses "
                             "invisible characters, or is too long. It was kept out of every model input; "
                             "check the quoted evidence against the document.",
    }
    if flag.code in texts:
        return texts[flag.code]
    if flag.source == "consistency":
        return "Consistency check between the documents and the form (code)."
    if flag.source == "document":
        return "Document check: d1 looked at the document; code confirmed it."
    if flag.source == "pattern":
        return "Pattern finding by the LLM, kept only because its cited fields exist."
    return ""


def show_oversight(app: Application):
    """What the reviewer sees before approving (D3): the proposed action, the evidence, the
    rule behind each flag, conflicts, the full notice text, and the approval history."""
    from loan_system import oversight
    snap = app.current_snapshot
    st.markdown("##### What you are asked to approve")
    if app.status == "denied":
        review = max((r for r in app.officer_reviews if r.decision == "denied"),
                     key=lambda r: r.id, default=None)
        prop = oversight.proposal(app, "deny", review.reason_codes if review else [])
    else:
        prop = oversight.proposal(app, "approve")
    st.markdown(f"**Proposed action:** {prop['summary']}.")
    expiry = settings_duration_text("APPROVAL_EXPIRY")
    st.caption(f"An approval authorizes exactly these actions and this content (content hash "
               f"`{prop['content_hash'][:16]}…`, snapshot `{(prop['snapshot_hash'] or 'none')[:16]}…`) "
               f"and expires {expiry} after it is given. If the case changes, the hash changes and "
               "the approval can't be executed.")
    for a in prop["actions"]:
        if a["action"] == "book_loan":
            pl = a["payload"]
            st.markdown(f"- **Book loan** in core banking: ${pl['amount']:,.2f}, "
                        f"{pl['interest_rate']}% for {pl['term_months']} months"
                        + (f", monthly payment ${pl['monthly_payment']:,.2f}"
                           if pl.get("monthly_payment") else ""))
        else:
            st.markdown(f"- **Send {a['payload']['notice_type'].replace('_', ' ')} notice** "
                        "through the notice service")
    with st.expander("Full notice text", expanded=False):
        st.code(prop["notice_text"], language="text")
    if oversight.needs_second_approval(app) and prop["kind"] == "approve":
        from loan_system import settings as _settings
        st.info(f"The loan is above ${_settings.number('SECOND_APPROVAL_ABOVE'):,.0f}: a senior "
                "officer must approve too before anything is booked.", icon="👥")
    conflicts = oversight.conflicts(app)
    if conflicts:
        st.markdown("**Conflicts**")
        for c in conflicts:
            st.warning(c, icon="⚡")
    if app.current_flags:
        st.markdown("**Rule behind each flag**")
        st.dataframe(pd.DataFrame([{"Flag": f.code, "Severity": f.severity, "Source": f.source,
                                    "Applicable rule": applicable_rule(f)}
                                   for f in app.current_flags]), hide_index=True, width="stretch")
    if snap is None:
        st.caption("No input snapshot for this case yet.")
    if app.approvals:
        st.markdown("**Approvals**")
        id_table(pd.DataFrame([{
            "Action": a.action, "By": a.decided_by, "Role": a.role, "Decision": a.decision,
            "Content hash": a.content_hash[:12], "Expires (UTC)": f"{a.expires_at:%Y-%m-%d %H:%M}",
            "Used": f"{a.used_at:%H:%M:%S}" if a.used_at else "",
            "State": "expired" if a.expired_at else ("invalidated: " + (a.invalid_reason or "")
                                                     if a.invalidated_at else "valid")}
            for a in sorted(app.approvals, key=lambda a: a.created_at)]), ["Content hash"])
    if app.outbox:
        st.markdown("**External actions (outbox)**")
        id_table(pd.DataFrame([{
            "Action": o.action, "Target": o.target, "Status": o.status, "Attempts": o.attempts,
            "Lookups": o.lookups, "Idempotency key": o.idempotency_key,
            "Last error": o.last_error or ""} for o in sorted(app.outbox, key=lambda o: o.created_at)]),
            ["Idempotency key"])


def settings_duration_text(base: str) -> str:
    from loan_system import settings as _settings
    seconds = _settings.duration(base).total_seconds()
    return f"{seconds / 3600:g} hours" if seconds >= 3600 else f"{seconds / 60:g} minutes"


DOC_LABELS = {"pay_stub": "Pay stub", "bank_statement": "Bank statement"}
REC_ICONS = {"approve": "🟢", "deny": "🔴", "refer": "🟡"}


def show_documents(app: Application):
    """Documents with a view/download button, hash check, and extracted fields."""
    from loan_system.documents import file_path, hash_matches

    docs = sorted(app.documents, key=lambda d: d.id)
    st.markdown("##### Documents and extracted fields")
    if not docs:
        st.caption("No documents on file for this application.")
        return
    for doc in docs:
        label = DOC_LABELS.get(doc.doc_type, doc.doc_type)
        intact = hash_matches(doc)
        with st.container(border=True):
            c1, c2 = st.columns([3, 1])
            c1.markdown(f"**{label}**: `{doc.original_filename}` · {doc.page_count} page(s) · "
                        f"{(doc.size_bytes or 0) / 1024:,.0f} KB · uploaded "
                        f"{doc.uploaded_at:%Y-%m-%d %H:%M} UTC")
            c1.caption(("✅ File unchanged since upload" if intact else
                        "🛑 File missing or changed since upload") + f" (SHA-256 {doc.sha256[:16]}…)")
            if intact:
                c2.download_button("View / download", file_path(doc).read_bytes(),
                                   file_name=doc.original_filename or f"{doc.doc_type}",
                                   mime=doc.mime_type, key=f"doc-{doc.id}")
            fields = list(doc.latest_fields().values())  # newest value per field
            if not fields:
                st.caption("Not read: the Document Reader did not run for this document.")
                continue
            st.dataframe(pd.DataFrame([{
                "Field": f.field_name, "Value": f.field_value if f.field_value is not None else "(not found)",
                "Page": f.source_page, "Needs review": "⚠️ yes" if f.needs_review else "",
                "Verified by officer": "✅" if f.verified_by_human else "",
                "Source": "computed by code" if f.extraction_model == "code" else f.extraction_model,
            } for f in fields]), hide_index=True, width="stretch")


def show_recommendation(rec):
    st.markdown("##### Recommendation")
    if rec is None:
        st.info("No recommendation recorded.")
        return
    icon = REC_ICONS.get(rec.recommendation, "")
    confidence = "" if rec.confidence is None else f" · confidence {rec.confidence:.2f}"
    if rec.passed_validation is None:
        validation = "not validated (no LLM recommendation)"
    else:
        validation = "✅ passed" if rec.passed_validation else "⚠️ failed"
    mode = {"kev": "Kev 4B (mode B)", "qwen": "Qwen on the case summary (mode A)"}.get(
        rec.mode or "", rec.mode or "earlier workflow")
    st.markdown(f"{icon} **{rec.recommendation.upper()}**{confidence} · validation: {validation}"
                f" · decision mode: {mode}")
    if rec.explanation:
        st.markdown(f"> {rec.explanation}")
        if rec.mode == "kev":
            st.caption("Filled in by code from the input snapshot and Kev's scores (a template; "
                       "no generated text). Every number was checked by code.")
        else:
            st.caption("Written by the LLM from the case summary only. Every number in it was "
                       "checked against the input snapshot by code.")
    show_kev_scores(rec.application_id)
    st.caption(f"Reason codes: {', '.join(rec.reason_codes) or 'none'}")
    if rec.review_reasons:
        st.markdown("**Review reasons:** " + "; ".join(rec.review_reasons))


def kev_score_row(application_id: int) -> dict:
    """The case's row of the kev_scores_wide view (latest snapshot), or {} (never calls Kev)."""
    from sqlalchemy import text
    try:
        with engine().connect() as c:
            row = c.execute(text("SELECT * FROM kev_scores_wide WHERE application_id = :a"),
                            {"a": application_id}).mappings().first()
    except Exception:  # noqa: BLE001 - the view exists only once Kev has answered
        return {}
    return {k: v for k, v in dict(row or {}).items()
            if k not in ("application_id", "snapshot_hash") and v is not None}


def kev_level(keyword: str, score: float):
    """'amber' when a Kev score asks for attention, from fixed thresholds (like the monitor)."""
    from loan_system import settings
    t = settings.number("KEV_ATTENTION_THRESHOLD")
    if keyword.startswith("consistent_"):
        return "amber" if score <= 1 - t else None
    if keyword in ("conflict", "delay_risk") or keyword.startswith("reason_") or keyword == "rec_deny":
        return "amber" if score >= t else None
    return None


def show_kev_scores(application_id: int):
    scores = kev_score_row(application_id)
    if not scores:
        return
    rows = [{"Keyword": k, "Score": f"{v:.2f}" + (" !" if kev_level(k, v) else ""),
             "Asks": ("recommendation (Q1)" if k.startswith("rec_") else
                      "principal adverse reason (Q2)" if k.startswith("reason_") else
                      "documents consistent (Q3)" if k.startswith("consistent_") else
                      "queue priority (H5)")} for k, v in scores.items()]
    df = pd.DataFrame(rows)

    def style(d):
        return [["background-color: rgba(237,161,0,0.25); font-weight: 600; text-align: right"
                 if c == "Score" and kev_level(k, scores[k]) else
                 ("text-align: right; font-variant-numeric: tabular-nums" if c == "Score" else "")
                 for c in d.columns] for k in d["Keyword"]]
    with st.expander(f"Kev's scores for this snapshot ({len(scores)} keywords)"):
        st.dataframe(df.style.apply(lambda d: pd.DataFrame(style(d), index=d.index,
                                                           columns=d.columns), axis=None),
                     hide_index=True, width="stretch")
        st.caption("From the kev_scores_wide view (one column per keyword). Amber with \"!\": a "
                   "score that asks for attention (KEV_ATTENTION_THRESHOLD). Kev never sees "
                   "gender or age, and its scores never change a calculation.")


def show_application(app: Application):
    """Render calculations, flags, score, contributions, and the recommendation for one application.
    Call inside an open Session so relationships can load."""
    applicant = app.applicant
    rec = app.current_recommendation  # the current run (a re-run adds new rows)
    score = app.current_risk_score

    st.subheader(f"Application #{app.id}: {applicant.full_name} (applicant #{applicant.id})")
    term = f"{app.term_months} months" if app.term_months else "term not given"
    # Income this application was scored with (the applicant row holds the latest profile).
    lti = next((c for c in app.current_calculations if c.metric == "loan_to_income"), None)
    income = lti.inputs.get("annual_income") if lti else applicant.annual_income
    st.caption(f"Status **{app.status}** · submitted {app.created_at:%Y-%m-%d %H:%M} UTC · "
               f"loan {app.loan_amount:,.0f} for {app.loan_intent} at {app.interest_rate}% "
               f"({term}) · stated income {income:,.0f}")
    if rec and rec.marked_for_additional_review:
        st.error("Marked for additional review: " + ", ".join(rec.review_reasons), icon="🚩")

    others = other_applications(app)
    if not others.empty:
        st.markdown(f"##### Other applications by this applicant ({len(others)})")
        st.dataframe(others, hide_index=True, width="stretch")

    start = app.run_start()
    if start is not None:
        done = [a for a in app.run_audit() if a.action == "re-run checks finished"]
        changes = done[-1].details if done else {}
        summary = "; ".join(filter(None, [
            ("flags removed: " + ", ".join(changes["flags_removed"]))
            if changes.get("flags_removed") else "",
            ("flags added: " + ", ".join(changes["flags_added"]))
            if changes.get("flags_added") else "",
            (f"recommendation {changes['recommendation_from']} → {changes['recommendation_to']}")
            if changes and changes.get("recommendation_from") != changes.get("recommendation_to")
            else ""]))
        st.info(f"Results recalculated after a correction by **{start.details.get('officer')}** "
                f"on {start.created_at:%Y-%m-%d %H:%M} UTC. Earlier results stay in the database "
                "and the audit log." + (f" Changes: {summary}." if summary else ""), icon="🔁")
    if app.status == "stopped_incomplete":
        st.warning("Stopped at the completeness check: the application is incomplete, so nothing "
                   "was scored. Ask the applicant for the missing items and submit again.",
                   icon="⏹️")

    show_documents(app)

    st.markdown("##### Calculations")
    calcs = app.current_calculations
    for col, calc in zip(st.columns(max(len(calcs), 1)), calcs):
        with col:
            st.metric(CALC_LABELS.get(calc.metric, calc.metric), format_calc(calc.metric, calc.value))
            for assumption in calc.assumptions:
                st.caption(f"Assumption: {assumption}")
            with st.expander("Inputs and formula"):
                st.json(calc.inputs)
                st.code(calc.code_used or "", language="text")

    st.markdown("##### Flags (rule checks and pattern review)")
    flags = sorted(app.current_flags,
                   key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.source != "rule"))
    if not flags:
        st.success("No flags.", icon="✅")
    for flag in flags:
        show_flag(flag)

    st.markdown("##### Model risk score")
    if score is None:
        st.info("No risk score recorded.")
    else:
        c1, c2 = st.columns([1, 3])
        c1.metric("Probability of default", format_probability(score.default_probability))
        c1.caption(f"Model {score.model_version}. Trained on synthetic data; a prototype score, "
                   "not a real-world estimate.")
        with c2:
            baseline = baseline_log_odds(score.model_version)
            if baseline is None:
                st.caption(f"Model file {score.model_version} is no longer in models/, so the "
                           "baseline is unknown; showing contributions only.")
            else:
                st.caption("How the score adds up: start at the baseline (an average applicant), "
                           "add each term's contribution, end at this applicant's score. "
                           "**Red steps raise** default risk; **blue steps lower** it. Pairs "
                           "(A × B) are interaction terms.")
                st.plotly_chart(waterfall_chart(baseline, score.contributions), width="stretch",
                                key=f"waterfall-{app.id}")
            with st.expander("Contribution bar chart", expanded=baseline is None):
                st.plotly_chart(contribution_chart(score.contributions), width="stretch",
                                key=f"contrib-{app.id}")

    show_recommendation(rec)
    st.info("This is a recommendation awaiting loan officer review. The system does not approve "
            "or deny loans; only an officer's decision on the review page is final.", icon="👤")


# ----------------------------------------------------------------------------- chat panel

CHAT_CSS = """
<style>
div[data-testid="stChatMessage"] {
  border-radius: 14px; padding: 0.45rem 0.7rem; margin-bottom: 0.35rem;
  background: rgba(137, 135, 129, 0.12);            /* assistant: neutral, both themes */
  max-width: 92%;
}
div[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
  flex-direction: row-reverse; margin-left: auto; text-align: right;
  background: rgba(42, 120, 214, 0.16);             /* user: the dashboard's blue */
}
div[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) p { text-align: right; }
/* the chat panel stays in view while the page scrolls */
div.st-key-chat-panel { position: sticky; top: 3.5rem; align-self: flex-start; }
/* identifiers (ids, hashes, keys) in Courier New */
code, .mono, div.st-key-chat-panel code { font-family: "Courier New", Courier, monospace !important; }
</style>
"""
CONTEXT_KEY = "chat_app_id"  # pages 3 and 4 store the application on screen here
DEFAULT_CHAT_MODEL = "qwen3.5:35b"
CHIP_COLORS = ["#4FC3F7", "#81C784", "#FFB74D", "#F06292", "#BA68C8", "#4DD0E1", "#AED581",
               "#FFD54F", "#E57373", "#9575CD", "#4DB6AC", "#FF8A65", "#90A4AE", "#DCE775"]


# ----------------------------------------------------------------------------- sign-in

LOGIN_CSS = """
<style>
div.st-key-pw-eye button { padding: 0 !important; min-height: 0 !important; line-height: 1 !important; }
div.st-key-pw-eye button p { font-size: 150px !important; line-height: 1 !important; }
div.st-key-login-user input, div.st-key-login-pw input { font-size: 20px !important; }
div.st-key-login-user input::placeholder, div.st-key-login-pw input::placeholder { font-size: 20px !important; }
div.st-key-login-pw button { display: none !important; }  /* the one visibility control is the ∅/O button */
/* the login page: no sidebar, everything centered */
section[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
[data-testid="stExpandSidebarButton"], [data-testid="stSidebarNav"] { display: none !important; }
div.st-key-login-box { max-width: 420px; margin: 8vh auto 0 auto; text-align: center; }
div.st-key-login-box [data-testid="stElementContainer"], div.st-key-login-box .stButton,
div.st-key-login-box [data-testid="stButton"] { display: flex; justify-content: center; width: 100% !important; }
div.st-key-login-box [data-testid="stTextInput"] { width: 100%; }
div.st-key-login-box input { text-align: center; }
div.st-key-login-box [data-testid="stAlert"] { width: 100%; text-align: center; }
</style>
"""
WRONG = "user name or password is wrong"


def bulk_intake() -> None:
    """The bulk intake tab (app/bulk_tab.py), imported when it is drawn."""
    if str(ROOT / "app") not in sys.path:
        sys.path.insert(0, str(ROOT / "app"))
    from bulk_tab import bulk_intake as _bulk
    _bulk()


def current_user() -> Optional[dict]:
    """The signed-in user: {username, display_name, role}, or None."""
    return st.session_state.get("user")


def user_can(action: str) -> bool:
    from loan_system import auth
    u = current_user()
    return bool(u) and auth.can(u["role"], action)


def require(action: str) -> dict:
    """Refuse in code a control the signed-in role can't use (the page also hides it)."""
    u = current_user()
    if not user_can(action):
        from loan_system import auth
        st.error(f"Not allowed for your role ({auth.ROLE_LABELS.get((u or {}).get('role'), 'not signed in')}).")
        st.stop()
    return u


def _idle_minutes() -> float:
    try:
        from loan_system import settings
        return float(settings.get("SESSION_IDLE_MINUTES") or 30)
    except ValueError:
        return 30.0


def sign_out(reason: str = "") -> None:
    from loan_system.db import log
    u = current_user()
    if u:
        from sqlalchemy.orm import Session as _S
        with _S(engine()) as s:
            log(s, "users", f"human:{u['username']}", "signed out", None, username=u["username"],
                reason=reason or "signed out")
            s.commit()
    for k in ("user", "last_active"):
        st.session_state.pop(k, None)
    if reason:
        st.session_state["login_notice"] = reason


def login_page() -> None:
    """One centered column, in order: the password visibility button (∅ hidden, O visible), the
    user name, the password, the sign-in button. The sidebar is hidden until the sign-in."""
    from sqlalchemy.orm import Session as _S
    from loan_system import auth
    auth.ensure_admin(engine())
    st.markdown(LOGIN_CSS, unsafe_allow_html=True)
    with st.container(key="login-box"):
        if notice := st.session_state.pop("login_notice", None):
            st.info(notice)
        visible = st.session_state.get("pw_visible", False)
        if st.button("O" if visible else "∅", type="tertiary", key="pw-eye",
                     help="Show or hide the password"):
            st.session_state["pw_visible"] = not visible
            st.rerun()
        name = st.text_input("User name", key="login-user", placeholder="User name",
                             label_visibility="collapsed")
        password = st.text_input("Password", key="login-pw", placeholder="Password",
                                 type="default" if visible else "password", label_visibility="collapsed")
        if st.button("Sign in", type="primary", key="login-go"):
            with _S(engine()) as s:
                u = auth.sign_in(s, name, password)
                if u is None:
                    st.error(WRONG)
                else:
                    st.session_state["user"] = {"username": u.username, "display_name": u.display_name,
                                                "role": u.role}
                    st.session_state["last_active"] = time.time()
                    st.session_state.pop("login-pw", None)
                    st.rerun()


def require_login() -> dict:
    """Every page requires a signed-in user; the login page shows until then. A session ends after
    SESSION_IDLE_MINUTES without activity."""
    u = current_user()
    now = time.time()
    if u and now - st.session_state.get("last_active", now) > _idle_minutes() * 60:
        sign_out(f"Signed out after {_idle_minutes():g} minutes without activity.")
        u = None
    if not u:
        login_page()
        st.stop()
    # The role can change (or the user be deactivated) while signed in: read it again.
    from sqlalchemy.orm import Session as _S
    from loan_system import auth
    with _S(engine()) as s:
        row = auth.get(s, u["username"])
        if row is None or not row.active:
            sign_out("Your account is no longer active.")
            login_page()
            st.stop()
        u["role"], u["display_name"] = row.role, row.display_name
    st.session_state["last_active"] = now
    return u


def emergency_state() -> Optional[dict]:
    from sqlalchemy.orm import Session as _S
    from loan_system import emergency
    with _S(engine()) as s:
        return emergency.state(s)


def sidebar_user(u: dict) -> None:
    from loan_system import auth
    with st.sidebar:
        st.markdown(f"**{u['display_name']}** · {auth.ROLE_LABELS.get(u['role'], u['role'])}  \n"
                    f"`{u['username']}`")
        if st.button("Sign out", key="nav-sign-out"):
            sign_out()
            st.rerun()
        if auth.can(u["role"], "emergency_stop") and not emergency_state():
            st.markdown("<style>div.st-key-nav-estop button{background:#c62828 !important;color:#fff !important;"
                        "border-color:#c62828 !important}</style>", unsafe_allow_html=True)
            if st.button("Emergency stop", key="nav-estop", type="primary"):
                record_emergency_stop(u)


def record_emergency_stop(u: dict) -> None:
    from loan_system import auth, emergency
    if not auth.can(u["role"], "emergency_stop"):
        st.error("Not allowed for your role.")
        return
    emergency.record_stop(engine(), u["username"], u["role"], source="dashboard")
    st.session_state["estop_message"] = "Emergency stop recorded; the supervisor and the worker apply it at once."
    st.rerun()


def emergency_banner() -> None:
    e = emergency_state()
    if e:
        st.markdown(f"<div style='background:#c62828;color:#fff;padding:.6rem 1rem;border-radius:6px;"
                    f"font-weight:600;margin-bottom:.6rem'>EMERGENCY STOP: no external action is sent and no "
                    f"new application is started. Stopped by {html_escape(e.get('by', '?'))} "
                    f"({html_escape(e.get('role', ''))}) at {html_escape(e.get('at', ''))} UTC.</div>",
                    unsafe_allow_html=True)


def html_escape(x) -> str:
    import html as _h
    return _h.escape(str(x))


# The chat panel's left border is a drag handle. Streamlit has no resizable columns, so a small
# script in the page (run in the dashboard's own window, nothing is loaded from outside) sets the
# two columns' widths while the border is dragged, and keeps the width in the browser's
# localStorage, so it stays the same on every page and after a reload.
CHAT_RESIZE_JS = r"""
<script>
(function () {
  const w = window.parent;
  if (w.__loanChatResize) { w.__loanChatResize(); return; }
  const doc = w.document;
  const KEY = "loanChatPanelWidth", MIN = 240;
  const style = doc.createElement("style");
  style.textContent = `
    .loan-chat-col { position: relative; }
    .loan-chat-handle { position: absolute; top: 0; bottom: 0; left: -9px; width: 10px; cursor: col-resize;
      z-index: 50; border-left: 2px solid transparent; }
    .loan-chat-handle:hover, .loan-chat-handle.drag { border-left: 2px solid rgba(42,120,214,.7); }
    .loan-chat-handle::after { content: ""; position: absolute; top: 45%; left: 1px; width: 4px; height: 44px;
      border-radius: 3px; background: rgba(137,135,129,.55); }`;
  doc.head.appendChild(style);
  function cols() {
    const panel = doc.querySelector("div.st-key-chat-panel");
    const col = panel && panel.closest('[data-testid="stColumn"]');
    const row = col && col.parentElement;
    const main = row && Array.from(row.children).find(c => c !== col && c.matches('[data-testid="stColumn"]'));
    return col && main ? { col, main, row } : null;
  }
  function apply(width) {
    const c = cols();
    if (!c || w.innerWidth < 640) return;
    const max = Math.max(MIN, c.row.getBoundingClientRect().width * 0.7);
    const px = Math.round(Math.min(Math.max(width, MIN), max));
    c.col.style.flex = `0 0 ${px}px`; c.col.style.width = `${px}px`; c.col.style.maxWidth = `${px}px`;
    c.main.style.flex = "1 1 0"; c.main.style.minWidth = "0";
  }
  function saved() { try { return parseFloat(w.localStorage.getItem(KEY)); } catch (e) { return NaN; } }
  function ensure() {
    const c = cols();
    if (!c) return;
    c.col.classList.add("loan-chat-col");
    if (!c.col.querySelector(":scope > .loan-chat-handle")) {
      const h = doc.createElement("div");
      h.className = "loan-chat-handle";
      h.title = "Drag to resize the assistant panel";
      h.addEventListener("mousedown", (e) => {
        e.preventDefault();
        const right = c.col.getBoundingClientRect().right;
        h.classList.add("drag"); doc.body.style.userSelect = "none"; doc.body.style.cursor = "col-resize";
        const move = (ev) => apply(right - ev.clientX);
        const up = () => {
          h.classList.remove("drag"); doc.body.style.userSelect = ""; doc.body.style.cursor = "";
          doc.removeEventListener("mousemove", move); doc.removeEventListener("mouseup", up);
          const now = cols();
          if (now) { try { w.localStorage.setItem(KEY, String(now.col.getBoundingClientRect().width)); } catch (e) {} }
        };
        doc.addEventListener("mousemove", move); doc.addEventListener("mouseup", up);
      });
      c.col.appendChild(h);
    }
    const s = saved();
    if (!isNaN(s) && Math.abs(c.col.getBoundingClientRect().width - s) > 2) apply(s);
  }
  w.__loanChatResize = ensure;
  new w.MutationObserver(() => ensure()).observe(doc.body, { childList: true, subtree: true });
  w.addEventListener("resize", () => { const s = saved(); if (!isNaN(s)) apply(s); });
  ensure();
})();
</script>
"""


def chat_resize_handle() -> None:
    import streamlit.components.v1 as components
    st.markdown("<style>div.st-key-chat-resize{height:0;overflow:hidden;margin:0}"
                "div.st-key-chat-resize iframe{height:0 !important}</style>", unsafe_allow_html=True)
    with st.container(key="chat-resize"):
        components.html(CHAT_RESIZE_JS, height=0)


def page_layout():
    """Sign-in first, then the page: content on the left and the assistant panel on the right.
    The panel renders first, so it still shows when the page calls st.stop() later; it is sticky,
    so it stays in view while the page scrolls. Its width is set by dragging its left border and
    kept (in the browser) on every page. On narrow screens Streamlit stacks the columns, which
    puts the panel below the content."""
    u = require_login()
    sidebar_user(u)
    if msg := st.session_state.pop("estop_message", None):
        st.warning(msg)
    main, side = st.columns([2.2, 1], gap="medium")
    with side:
        with st.container(key="chat-panel"):
            chat_panel()
        chat_resize_handle()
    main.__enter__()  # everything the page draws after this call goes into the left column
    emergency_banner()
    return main


@st.cache_data(ttl=3600, show_spinner=False)
def _tool_models() -> dict:
    from loan_system import llm
    return llm.tool_models()


@st.cache_data(ttl=20, show_spinner=False)
def _loaded_models() -> list[str]:
    from loan_system import llm
    return [m["name"] for m in llm.loaded_models(timeout=5)]


def chat_models() -> list[str]:
    """Models that can use tools, read from the school server (llm.tool_models); the default
    first."""
    names = [m["name"] for m in (_tool_models().get("models") or []) if m.get("tools")]
    if DEFAULT_CHAT_MODEL in names:
        names.remove(DEFAULT_CHAT_MODEL)
        names.insert(0, DEFAULT_CHAT_MODEL)
    return names


def model_chips() -> str:
    """The chat model chips above the input: short uppercase labels, each in its own color with a
    thin border of that color; the selected one filled. A dot marks models loaded on the server.
    The choice applies to the chat and the review tool only (the vision fallback stays on Qwen)."""
    names = chat_models() or [DEFAULT_CHAT_MODEL]
    loaded = set(_loaded_models())
    st.session_state.setdefault("chat_model", DEFAULT_CHAT_MODEL if DEFAULT_CHAT_MODEL in names else names[0])
    if st.session_state["chat_model"] not in names:
        st.session_state["chat_model"] = names[0]
    css = ["<style>",
           "div.st-key-chat-chips div[data-testid='stButtonGroup'] { gap: 0.3rem; flex-wrap: wrap; }",
           "div.st-key-chat-chips button { background: transparent !important; border-radius: 999px !important;"
           " padding: 0.05rem 0.55rem !important; min-height: 1.4rem !important; }",
           "div.st-key-chat-chips button p { font-size: 0.66rem !important; text-transform: uppercase;"
           " letter-spacing: 0.04em; font-weight: 600; }"]
    for i, _ in enumerate(names):
        c = CHIP_COLORS[i % len(CHIP_COLORS)]
        sel = f"div.st-key-chat-chips div[data-testid='stButtonGroup'] > div > button:nth-of-type({i + 1})"
        css.append(f"{sel} {{ border: 1px solid {c} !important; color: {c} !important; }}")
        css.append(f"{sel} p {{ color: {c} !important; }}")
        css.append(f"{sel}[aria-checked='true'] {{ background: {c} !important; }}")
        css.append(f"{sel}[aria-checked='true'] p {{ color: #111 !important; }}")
    css.append("</style>")
    st.markdown("\n".join(css), unsafe_allow_html=True)
    with st.container(key="chat-chips"):
        choice = st.pills("Chat model", names, key="chat-model-pick", label_visibility="collapsed",
                          default=st.session_state["chat_model"],
                          format_func=lambda n: f"{n} ●" if n in loaded else n)
    if choice:
        st.session_state["chat_model"] = choice
    st.caption(f"Tools: {len(names)} school-server models that can use tools "
               f"(checked {(_tool_models().get('checked_at') or '')[:10]}); ● loaded now.")
    return st.session_state["chat_model"]


ID_HINTS = ("event", "key", "hash", "run", "trace", "worker", "case", "application", "id", "sample",
            "snapshot", "pid", "action id")


def id_table(df: pd.DataFrame, id_cols: Optional[list[str]] = None, max_height: int = 420) -> None:
    """A read-only table as HTML, so identifiers (ids, hashes, idempotency keys, sample ids) show
    in Courier New and everything else in the normal font. st.dataframe draws its cells on a
    canvas with one font, so this is used for the tables that show identifiers."""
    import html as _html
    if df.empty:
        st.caption("No rows.")
        return
    cols = list(df.columns)
    ids = set(id_cols if id_cols is not None else
              [c for c in cols if any(h == str(c).lower() or str(c).lower().startswith(h + " ")
                                      or str(c).lower().endswith(" " + h) for h in ID_HINTS)])
    head = "".join(f"<th>{_html.escape(str(c))}</th>" for c in cols)
    body = []
    for _, row in df.iterrows():
        cells = []
        for c in cols:
            v = row[c]
            text = "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)
            cls = []
            if c in ids:
                cls.append("mono")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and c not in ids:
                cls.append("num")
            cells.append(f"<td class='{' '.join(cls)}'>{_html.escape(text)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(
        "<style>.idt-wrap{max-height:%dpx;overflow:auto;border:1px solid rgba(137,135,129,.3);border-radius:8px}"
        ".idt{border-collapse:collapse;width:100%%;font-size:.86rem}"
        ".idt th{position:sticky;top:0;background:rgba(137,135,129,.18);text-align:left;font-weight:600;padding:.35rem .55rem}"
        ".idt td{padding:.3rem .55rem;border-top:1px solid rgba(137,135,129,.18)}"
        ".idt td.mono{font-family:'Courier New',Courier,monospace}"
        ".idt td.num{text-align:right;font-variant-numeric:tabular-nums}</style>" % max_height
        + "<div class='idt-wrap'><table class='idt'><thead><tr>" + head + "</tr></thead><tbody>"
        + "".join(body) + "</tbody></table></div>", unsafe_allow_html=True)


def show_tools_used(turn: dict) -> None:
    """Under an answer: each tool the assistant used, what it was asked, its time, and whether it
    succeeded, with the model that answered."""
    tools = turn.get("tools") or []
    lines = [f"Model `{turn.get('model') or '?'}`"]
    for c in tools:
        if isinstance(c, dict):
            lines.append(f"{'✓' if c.get('ok') else '✗'} **{c['tool']}**: {c.get('asked', '')} "
                         f"· {c.get('seconds', 0):.2f} s" + ("" if c.get("ok") else " · failed"))
        else:
            lines.append(f"**{c}**")
    with st.expander(f"Tools used ({len(tools)})", expanded=False):
        st.markdown("  \n".join(lines))


def show_query(q: dict):
    """A query_data result: how the question was read, the table, and the chosen chart."""
    st.caption("Read as: " + q["reading"])
    df = pd.DataFrame(q["rows"])
    if df.empty:
        st.caption("No rows.")
        return
    st.dataframe(df, hide_index=True, width="stretch")
    groups = q["spec"]["group_by"]
    if q["chart"] != "none" and groups:
        label = groups[0] if len(groups) == 1 else None
        if label is None:
            df["group"] = df[groups[0]].astype(str) + " · " + df[groups[1]].astype(str)
            label = "group"
        if q["chart"] == "pie":
            fig = go.Figure(go.Pie(labels=df[label].astype(str), values=df["value"]))
        elif q["chart"] == "line":
            fig = go.Figure(go.Scatter(x=df[label].astype(str), y=df["value"], mode="lines+markers"))
        else:
            fig = go.Figure(go.Bar(x=df[label].astype(str), y=df["value"]))
        fig.update_layout(height=260, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(fig, width="stretch", key=f"q-{id(q)}")
    if q.get("note"):
        st.caption(q["note"])


def chat_panel():
    from loan_system.assistant import ask

    st.markdown(CHAT_CSS, unsafe_allow_html=True)
    ok, model_name = llm_status()
    model = scorer()
    st.markdown("**Assistant**")
    if not ok or model is None:
        st.info("Assistant unavailable." + ("" if ok else " The LLM server did not answer."),
                icon="💬")
        return
    st.caption("Answers questions about the data and applications. It can't make or change "
               "decisions.")
    app_id = st.session_state.get(CONTEXT_KEY)
    if app_id is not None:
        st.caption(f"Context: application `#{app_id}`")
    history = st.session_state.setdefault("chat_history", [])
    window = st.container(border=True, key="chat-window")   # the messages and the input box
    with window:
        box = st.container(height=400, border=False)
        question = st.chat_input("Ask about the data or an application", key="chat-input")
    with box:
        for turn in history:
            with st.chat_message(turn["role"]):
                st.markdown(turn["content"])
                if turn.get("warning"):
                    st.warning(turn["warning"], icon="⚠️")
                for q in turn.get("queries") or []:
                    show_query(q)
                for r in turn.get("reports") or []:
                    show_report_link(r)
                if turn["role"] == "assistant":
                    show_tools_used(turn)
    chosen = model_chips()
    if st.button("Clear chat", key="chat-clear"):
        st.session_state["chat_history"] = []
        st.rerun()
    if question:
        with box:
            with st.chat_message("user"):
                st.markdown(question)
            with st.chat_message("assistant"):
                loading = chosen not in set(_loaded_models())
                with st.spinner("Model loading on the school server…" if loading else "Thinking…"):
                    try:
                        plain = [{"role": t["role"], "content": t["content"]} for t in history]
                        answer = ask(question, plain, engine=engine(), scorer=model,
                                     role=(current_user() or {}).get("role"),
                                     context_app_id=app_id, model=chosen)
                        text = answer.text
                        warning = ("Unverified numbers: " + ", ".join(answer.unsupported_numbers)
                                   + ". They don't match any tool result; check before relying "
                                   "on them.") if answer.unsupported_numbers else None
                        tools, queries = answer.tool_calls, answer.queries
                        reports, used = getattr(answer, "reports", []), answer.model or chosen
                    except Exception as exc:  # the page keeps working without the assistant
                        text, warning, tools = "Assistant unavailable right now.", str(exc)[:300], []
                        queries, reports, used = [], [], chosen
        _loaded_models.clear()
        history += [{"role": "user", "content": question},
                    {"role": "assistant", "content": text, "warning": warning, "tools": tools,
                     "queries": queries, "reports": reports, "model": used}]
        st.rerun()


def show_report_link(r: dict) -> None:
    """A review created by the review tool: open and download it from the chat."""
    from pathlib import Path as _P
    path = _P(r.get("path") or "")
    if path.exists():
        st.download_button(f"Download {path.name}", data=path.read_bytes(), file_name=path.name,
                           mime="text/html", key=f"dl-{path.name}")
        with st.expander("Open the review", expanded=False):
            import streamlit.components.v1 as components
            components.html(path.read_text(encoding="utf-8"), height=480, scrolling=True)

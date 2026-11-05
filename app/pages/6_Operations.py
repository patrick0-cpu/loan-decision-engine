from datetime import timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shared import engine, format_probability, page_layout

st.set_page_config(page_title="Operations", page_icon="🛠️", layout="wide")
page_layout()

import events  # noqa: E402
import monitor  # noqa: E402
import oversight  # noqa: E402
import queue_priority  # noqa: E402
import receiver  # noqa: E402
import timeline  # noqa: E402
import timeline_chart  # noqa: E402
from db import (Application, AuditLog, Control, Event, OutboxAction, utcnow)  # noqa: E402

st.title("Operations")
st.caption("Everything here is read from the database. Interventions are recorded as events; "
           "the worker applies them (nothing is sent from this page).")
if message := st.session_state.pop("ops_message", None):
    st.success(message, icon="✅")

LEVEL_STYLE = {"red": "background-color: rgba(227,73,72,0.22); color: inherit; font-weight: 600",
               "amber": "background-color: rgba(237,161,0,0.25); color: inherit; font-weight: 600"}


def fmt(column: str, value) -> str:
    if column.endswith("(h)"):
        text = f"{value:.2f}"
    else:
        text = f"{int(value)}"
    level = monitor.cell_level(column, value)
    if level is None:
        return text
    marker = "overdue" if column == "Overdue" else "!"
    return f"{text} {marker}"


# ------------------------------------------------------------------ monitor (auto-refresh)
@st.fragment(run_every=5)
def monitor_view():
    with Session(engine()) as s:
        rows, items = monitor.table(s)
        queue, ordering = queue_priority.build(s)
        rank = {q.app.id: n for n, q in enumerate(queue)}
        qmap = {q.app.id: q for q in queue}
        recs = {}
        for i in items:
            app = s.get(Application, i.application_id)
            r = app.current_recommendation
            recs[i.application_id] = r.recommendation if r else ""
    has_kev = any(q.scores for q in queue)
    columns = [c for c in monitor.COLUMNS if c != "Needs attention" or has_kev]
    data = pd.DataFrame([{"Work waiting for a person": k, **{c: fmt(c, v[c]) for c in columns}}
                         for k, v in rows.items()])
    raw = {k: v for k, v in rows.items()}

    def style(df):
        out = pd.DataFrame("", index=df.index, columns=df.columns)
        for i, kind in enumerate(df["Work waiting for a person"]):
            for c in columns:
                level = monitor.cell_level(c, raw[kind][c])
                out.iloc[i, df.columns.get_loc(c)] = (LEVEL_STYLE[level] + ";") if level else ""
                out.iloc[i, df.columns.get_loc(c)] += "text-align: right; font-variant-numeric: tabular-nums"
        return out

    st.subheader("Monitor")
    st.caption(f"Refreshes every 5 seconds · {utcnow():%H:%M:%S} UTC. Red: overdue, failed, or "
               "waiting past the review deadline. Amber: due soon, waiting past "
               f"{monitor.settings.number('WAITING_WARN_SHARE'):.0%} of the deadline, or needs "
               "attention. Colored cells also carry a marker (\"!\" or \"overdue\"). Times in hours. "
               "Click a cell to list the cases it counts, or a row name for all of its cases.")
    event = st.dataframe(data.style.apply(style, axis=None), hide_index=True, width="stretch",
                         on_select="rerun", selection_mode="single-cell", key="monitor")
    cells = (event.selection.get("cells") if hasattr(event, "selection") else None) or []
    kind, column = "Total", None
    if cells:
        r, c = cells[0]
        kind = data.iloc[r]["Work waiting for a person"]
        column = None if c == "Work waiting for a person" else c
    chosen = monitor.matching(items, kind, column)
    chosen.sort(key=lambda i: rank.get(i.application_id, 10 ** 6))
    st.markdown(f"**Cases: {kind}" + (f" · {column}" if column else "") + f"** ({len(chosen)}, "
                f"{ordering})")
    if chosen:
        listing = pd.DataFrame([{
            "Case": i.application_id, "Work": i.kind, "Action needed": qmap[i.application_id].action_needed
            if i.application_id in qmap else i.detail,
            "Why": qmap[i.application_id].tier_reason if i.application_id in qmap else i.detail,
            "Detail": i.detail,
            "Due in (h)": None if i.due_in is None else round(i.due_in.total_seconds() / 3600, 2),
            "Waiting (h)": round(i.waiting.total_seconds() / 3600, 2),
            "Recommendation": recs.get(i.application_id, ""),
            "Role": oversight.ROLE_LABELS[qmap[i.application_id].role]
            if i.application_id in qmap else "Senior officer",
            "Scores": ", ".join(f"{k} {v:.2f}" for k, v in qmap[i.application_id].scores.items())
            if i.application_id in qmap else ""} for i in chosen])
        pick = st.dataframe(listing, hide_index=True, width="stretch", on_select="rerun",
                            selection_mode="single-row", key="monitor-cases")
        sel = pick.selection.get("rows") if hasattr(pick, "selection") else []
        if sel:
            st.session_state["open_case"] = int(listing.iloc[sel[0]]["Case"])
            st.switch_page("pages/4_Officer_review_queue.py")
    else:
        st.caption("Nothing waiting here.")


monitor_view()

# ------------------------------------------------------------------ operational counts
with Session(engine()) as s:
    now = utcnow()
    deadline = monitor.settings.duration("REVIEW_DEADLINE")
    waiting = s.scalars(select(Application).where(Application.status.in_(
        queue_priority.WAITING_STATES))).all()
    ages = [now - (a.status_changed_at or a.created_at) for a in waiting]
    past = sum(1 for a in ages if a > deadline)
    escalations = s.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.step == "state", AuditLog.action.like("%-> escalated"))) or 0
    ev_counts = dict(s.execute(select(Event.status, func.count()).group_by(Event.status)).all())
    duplicates = s.scalar(select(func.sum(Event.duplicates))) or 0
    ob_counts = dict(s.execute(select(OutboxAction.status, func.count())
                               .group_by(OutboxAction.status)).all())
    paused_row = s.get(Control, "sending_paused")
    paused = bool(paused_row and paused_row.value)
    errors = s.scalars(select(AuditLog).where(
        AuditLog.action.like("%failed%") | AuditLog.action.like("%rejected%")
        | AuditLog.action.like("unconfirmed%")).order_by(AuditLog.id.desc()).limit(15)).all()
    error_rows = [{"Time (UTC)": f"{a.created_at:%Y-%m-%d %H:%M:%S}", "Case": a.application_id,
                   "Step": a.step, "What": a.action,
                   "Detail": str((a.details or {}).get("error") or (a.details or {}).get("reason") or "")[:160]}
                  for a in errors]
    pending_actions = [(o.action_id, o.application_id, o.action, o.idempotency_key)
                       for o in s.scalars(select(OutboxAction).where(
                           OutboxAction.status == "pending", OutboxAction.attempts == 0)).all()]
    failed_actions = [(o.action_id, o.application_id, o.action, o.idempotency_key)
                      for o in s.scalars(select(OutboxAction).where(OutboxAction.status == "failed")).all()]

st.subheader("Operations")
c = st.columns(6)
c[0].metric("Cases waiting", len(waiting))
c[1].metric("Oldest wait (h)", f"{max(ages).total_seconds() / 3600:.1f}" if ages else "0")
c[2].metric("Past review deadline", past)
c[3].metric("Escalations (all time)", escalations)
c[4].metric("Events pending / failed", f"{ev_counts.get('pending', 0)} / {ev_counts.get('failed', 0)}")
c[5].metric("Duplicate events detected", duplicates)
st.markdown("**Outbox actions by status:** " + (", ".join(f"{k} {v}" for k, v in sorted(ob_counts.items()))
                                               or "none") + (" · **sending is PAUSED**" if paused else ""))

# ------------------------------------------------------------------ review time and chat cost
import operating_cost  # noqa: E402

with Session(engine()) as s:
    rc = operating_cost.review_cost(s)
    cc = operating_cost.chat_cost_this_month(s)
st.subheader("Review time and chat cost")
c = st.columns(4)
c[0].metric("Median review time (min)", f"{rc['median_minutes']:.1f}" if rc["median_minutes"] is not None else "–",
            help="From \"opened case\" on page 4 to the decision, per decision; reviews over "
                 f"{operating_cost.REVIEW_TIME_MAX_MINUTES} minutes are ignored.")
c[1].metric("Officer cost per case", f"${rc['cost_per_case']:.2f}" if rc["cost_per_case"] is not None else "–",
            help="Review minutes × wage / 60.")
c[2].metric(f"Chat cost this month ({cc['month']})",
            f"${cc['low']:.4f} to ${cc['high']:.4f}" if cc["calls"] else "$0",
            help="The assistant's logged input and output tokens, at the lowest and highest "
                 "OpenRouter provider price for the same model.")
c[3].metric("Chat LLM calls this month", cc["calls"])
st.caption(f"From audit_log. Review time: {rc['reviews']} decisions with an \"opened case\" row; "
           f"wage ${rc['wage']} an hour (BLS median for loan officers, {rc['wage_as_of']}, "
           f"{rc['wage_source']}). Chat: {cc['input_tokens']:,} input and {cc['output_tokens']:,} "
           f"output tokens; OpenRouter prices looked up {cc['looked_up']}, for the same model from "
           "hosted providers, not the school server's cost (which is nothing per call)."
           + (f" {cc['unpriced_calls']} calls used a model with no listing and are not priced."
              if cc["unpriced_calls"] else ""))

# ------------------------------------------------------------------ interventions
st.subheader("Interventions")
st.caption("Each needs your name and is recorded as an event; the worker applies it and writes "
           "an audit row.")
who = st.text_input("Your name *", key="ops-name").strip()


def record(type_, payload, app_id=None, msg=""):
    if not who:
        st.error("Enter your name first.")
        return
    events.record(engine(), events.new_event_id("ops"), type_, "dashboard",
                  dict(payload, officer=who), application_id=app_id, actor=f"human:{who}")
    st.session_state["ops_message"] = msg + " The worker applies it on its next cycle."
    st.rerun()


i1, i2, i3 = st.columns(3)
with i1:
    st.markdown("**Cancel a pending action** (before it is sent; the case returns to review)")
    if pending_actions:
        opts = {f"#{a} {act} ({k[:24]}…)": aid for aid, a, act, k in pending_actions}
        choice = st.selectbox("Pending action", list(opts), key="cancel-pick")
        if st.button("Cancel action"):
            record("cancel_action", {"action_id": opts[choice]}, None, "Cancel recorded.")
    else:
        st.caption("No action is waiting to be sent.")
with i2:
    st.markdown("**Pause or resume sending** (events are still recorded while paused)")
    st.caption(f"Sending is currently **{'paused' if paused else 'running'}**.")
    if st.button("Resume sending" if paused else "Pause sending"):
        record("resume_sending" if paused else "pause_sending", {}, None,
               "Resume recorded." if paused else "Pause recorded.")
with i3:
    st.markdown("**Retry a failed action** (same idempotency key: no double effect)")
    if failed_actions:
        opts = {f"#{a} {act} ({k[:24]}…)": aid for aid, a, act, k in failed_actions}
        choice = st.selectbox("Failed action", list(opts), key="retry-pick")
        if st.button("Retry action"):
            record("retry_action", {"action_id": opts[choice]}, None, "Retry recorded.")
    else:
        st.caption("No failed actions.")

if error_rows:
    st.subheader("Recent errors and rejections")
    st.dataframe(pd.DataFrame(error_rows), hide_index=True, width="stretch")

# ------------------------------------------------------------------ run timeline
st.subheader("Run timeline")
with Session(engine()) as s:
    apps = s.scalars(select(Application).order_by(Application.id.desc()).limit(200)).all()
    app_opts = {f"#{a.id}: {a.applicant.full_name} ({a.status})": a.id for a in apps}
if not app_opts:
    st.info("No applications yet.")
else:
    app_id = app_opts[st.selectbox("Application", list(app_opts), key="tl-app")]
    with Session(engine()) as s:
        run_list = timeline.runs(s, app_id)
    if not run_list:
        st.info("No recorded runs for this application.")
    else:
        run_opts = {"All runs of this application (with restarts between them)": None}
        run_opts.update({f"{r[1]:%Y-%m-%d %H:%M:%S} → {r[2]:%H:%M:%S} · run {r[0][:10]}… · "
                         f"{r[3]} rows": r[0] for r in run_list})
        run_id = run_opts[st.selectbox("Run", list(run_opts), index=len(run_opts) - 1, key="tl-run")]
        with Session(engine()) as s:
            entries = (timeline.build_all(s, app_id) if run_id is None
                       else timeline.build(s, app_id, run_id))
        st.plotly_chart(timeline_chart.figure(entries), width="stretch", key="tl-chart")
        st.dataframe(pd.DataFrame([{
            "Start (UTC)": f"{e.start:%H:%M:%S.%f}"[:-3], "Kind": e.kind, "What": e.name,
            "Status": e.status, "Duration (s)": e.duration, "Detail": e.detail} for e in entries]),
            hide_index=True, width="stretch")


# ------------------------------------------------------------------ receiver
def receiver_view():
    st.subheader("Receiver (simulated external systems)")
    st.caption("What the notice service and the core banking system have actually done, read "
               "through the receiver's own interface. Each row is one effect; a repeated "
               "idempotency key is counted, not processed again.")
    e = receiver.effects()
    c1, c2, c3 = st.columns(3)
    c1.metric("Loans booked", e["loans_booked"])
    c2.metric("Notices sent", e["notices_sent"])
    c3.metric("Repeated keys (no second effect)", e["repeated_keys"])
    if e["rows"]:
        st.dataframe(pd.DataFrame(e["rows"]), hide_index=True, width="stretch")
    else:
        st.info("The receiver hasn't processed anything yet.")


receiver_view()


# ------------------------------------------------------------------ shadow mode (evaluation)
def shadow_view():
    from db import Recommendation
    with Session(engine()) as s:
        rows = s.scalars(select(Recommendation).where(Recommendation.official.is_(False))
                         .order_by(Recommendation.id.desc()).limit(100)).all()
        out = []
        for r in rows:
            off = s.scalars(select(Recommendation).where(
                Recommendation.application_id == r.application_id,
                Recommendation.snapshot_hash == r.snapshot_hash,
                Recommendation.official.is_(True))).first()
            out.append({"Case": r.application_id, "Snapshot": (r.snapshot_hash or "")[:12],
                        "Official mode": off.mode if off else "", "Official": off.recommendation if off else "",
                        "Shadow mode": r.mode, "Shadow": r.recommendation,
                        "Agree": "yes" if off and off.recommendation == r.recommendation else "NO"})
    import settings
    st.subheader("Shadow mode (the safeguard on Kev's recommendations)")
    mode = settings.get("SHADOW_MODE").strip().lower()
    st.caption(f"SHADOW_MODE={mode}"
               + (f", every {int(settings.number('SHADOW_SAMPLE_EVERY'))}th application by id"
                  if mode == "sample" else "")
               + ". On a shadowed case Qwen (Mode A) also runs on the same snapshot; its record is "
               "unofficial and shown only here. A disagreement escalates the case to the senior "
               "officer.")
    if out:
        compared = [r for r in out if r["Official"]]
        agree = sum(r["Agree"] == "yes" for r in compared)
        c1, c2 = st.columns(2)
        c1.metric("Shadowed cases (last 100)", len(compared))
        c2.metric("Agreement with Kev", f"{agree}/{len(compared)} ({agree / len(compared):.0%})"
                  if compared else "–")
        st.dataframe(pd.DataFrame(out), hide_index=True, width="stretch")
    else:
        st.caption("No shadow records.")


shadow_view()

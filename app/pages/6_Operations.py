from datetime import timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shared import (current_user, engine, format_probability, id_table, page_layout,
                    record_emergency_stop, user_can)

st.set_page_config(page_title="Operations", page_icon="🛠️", layout="wide")
page_layout()

from loan_system import events  # noqa: E402
from loan_system import monitor  # noqa: E402
from loan_system import oversight  # noqa: E402
from loan_system import queue_priority  # noqa: E402
from loan_system import receiver  # noqa: E402
from loan_system import timeline  # noqa: E402
from loan_system import timeline_chart  # noqa: E402
from loan_system.db import (Application, AuditLog, Control, Event, OutboxAction, utcnow)  # noqa: E402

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
from loan_system import operating_cost  # noqa: E402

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

# ------------------------------------------------------------------ emergency stop
from loan_system import auth, emergency  # noqa: E402

me = current_user()
who = me["username"]
st.subheader("Emergency stop")
with Session(engine()) as _s:
    _stop = emergency.state(_s)
if _stop:
    st.error(f"Stopped by {_stop.get('by')} ({_stop.get('role')}) at {_stop.get('at')} UTC: no external "
             "action is sent and no new application is started. Waiting work stays pending.")
    if user_can("resume"):
        with st.form("estop-resume"):
            why = st.text_input("Reason for resuming *")
            go = st.form_submit_button("Resume")
        if go:
            if not why.strip():
                st.error("A reason is required.")
            else:
                emergency.record_resume(engine(), who, why.strip())
                st.session_state["ops_message"] = "Resume recorded; the supervisor and the worker apply it at once."
                st.rerun()
    else:
        st.caption("Only an administrator can resume.")
elif user_can("emergency_stop"):
    st.markdown("<style>div.st-key-ops-estop button{background:#c62828 !important;color:#fff !important;"
                "border-color:#c62828 !important}</style>", unsafe_allow_html=True)
    st.caption("Stops at once: no outbox action is sent (sends and retries pause), no new application "
               "worker starts, and new applications can't be submitted. Running workers finish or "
               "release their current step; nothing is lost.")
    if st.button("Emergency stop", key="ops-estop", type="primary"):
        record_emergency_stop(me)
else:
    st.caption("Not stopped. The emergency stop is for senior officers and administrators.")

# ------------------------------------------------------------------ interventions
NEEDS = {"cancel_action": "interventions", "pause_sending": "interventions", "resume_sending": "interventions",
         "retry_action": "interventions", "workers_limit": "worker_controls", "workers_pause": "worker_controls",
         "workers_resume": "worker_controls"}


def record(type_, payload, app_id=None, msg=""):
    if not user_can(NEEDS.get(type_, "interventions")):   # refused in code, not only hidden
        st.error(f"Not allowed for your role ({auth.ROLE_LABELS[me['role']]}).")
        return
    events.record(engine(), events.new_event_id("ops"), type_, "dashboard",
                  dict(payload, officer=who, user=who), application_id=app_id, actor=f"human:{who}")
    st.session_state["ops_message"] = msg + (" The supervisor applies it within a second." if type_.startswith("workers_") else " The worker applies it on its next cycle.")
    st.rerun()


st.subheader("Interventions")
st.caption(f"Recorded as events with your user ({who}); the worker applies them and writes an audit row.")
if not user_can("interventions"):
    st.caption("Interventions are for senior officers and administrators.")
if user_can("interventions"):   # hidden here, refused in record() too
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

# ------------------------------------------------------------------ workers
st.subheader("Workers")
import time as _time  # noqa: E402

with Session(engine()) as s:
    _row = s.get(Control, "supervisor_state")
    _state = dict(_row.value) if _row and _row.value else None
_live = bool(_state and not _state.get("stopped") and _time.time() - _state.get("heartbeat", 0) < 10)
if not _live:
    st.info("The supervisor isn't running (start the system with `python run.py`). Controls are "
            "recorded and applied when it starts.")
_plan = (_state or {}).get("plan") or {}
_res = _plan.get("resources") or {}
if _live:
    _wk = pd.DataFrame([{"Worker": w["id"], "Pid": w["pid"], "Role": "permanent" if w["role"] == "main"
                         else "application", "Application": w.get("application_id") or "",
                         "Event": w.get("event_id") or "", "Started": w["started"]}
                        for w in _state.get("workers") or []])
    id_table(_wk, ["Worker", "Pid", "Application", "Event"])
w1, w2, w3, w4 = st.columns(4)
w1.metric("Current limit", _plan.get("limit", "–"), help=_plan.get("limit_reason"))
w2.metric("Auto limit", (_plan.get("auto") or {}).get("limit", "–"),
          help=f"min(cpu {(_plan.get('auto') or {}).get('cpu_term')}, memory "
               f"{(_plan.get('auto') or {}).get('mem_term')})")
w3.metric("Suggested", _plan.get("suggested", "–"))
w4.metric("Starting new workers", "paused" if (_state or {}).get("paused") else "allowed")
if _plan:
    st.caption(f"Suggested: {_plan.get('suggested_reason')}. Resources found: {_res.get('cores')} cores, "
               f"{_res.get('memory_available_gb')} of {_res.get('memory_total_gb')} GB memory free, "
               f"GPU {_res.get('gpu') or 'none'}"
               + (f" ({_res.get('gpu_memory_free_mb')} of {_res.get('gpu_memory_total_mb')} MB free)"
                  if _res.get('gpu') else "")
               + f"; Kev serves {_plan.get('kev_slots')} request(s) at once ({_plan.get('kev_slots_source')}); "
               f"Kev share {_plan.get('kev_share')} ({_plan.get('kev_share_source') or 'not measured'}).")
if not user_can("worker_controls"):
    st.caption("Worker controls are for administrators.")
else:
    c_lim, c_btn, c_pause = st.columns([2, 1, 1])
    with c_lim:
        new_limit = st.number_input("New limit (application workers)", min_value=1, max_value=64,
                                    value=int(_plan.get("limit") or 1), step=1, key="workers-limit")
    with c_btn:
        st.write("")
        if st.button("Set limit"):
            record("workers_limit", {"limit": int(new_limit)}, None, f"Limit {int(new_limit)} recorded.")
    with c_pause:
        st.write("")
        if (_state or {}).get("paused"):
            if st.button("Resume starting workers"):
                record("workers_resume", {}, None, "Resume recorded.")
        elif st.button("Pause starting workers"):
            record("workers_pause", {}, None, "Pause recorded.")
st.caption("Lowering the limit or pausing never stops a worker mid-application: running workers "
           "finish their application, and no new one starts beyond the limit. The supervisor "
           "applies these controls.")

if error_rows:
    st.subheader("Recent errors and rejections")
    id_table(pd.DataFrame(error_rows), ["Case"])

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
        id_table(pd.DataFrame([{
            "Start (UTC)": f"{e.start:%H:%M:%S.%f}"[:-3], "Kind": e.kind, "What": e.name,
            "Status": e.status, "Duration (s)": e.duration, "Detail": e.detail} for e in entries]),
            [])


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
        id_table(pd.DataFrame(e["rows"]))
    else:
        st.info("The receiver hasn't processed anything yet.")


receiver_view()


# ------------------------------------------------------------------ users (administrator)
def users_view():
    if not user_can("users"):
        return
    st.subheader("Users")
    st.caption("Who can sign in and with which role. Passwords are stored only as salted hashes; "
               "every change has an audit row (without the password).")
    with Session(engine()) as s:
        rows = [{"User": u.username, "Name": u.display_name, "Role": auth.ROLE_LABELS[u.role],
                 "Active": "yes" if u.active else "no",
                 "Last sign-in (UTC)": f"{u.last_sign_in:%Y-%m-%d %H:%M}" if u.last_sign_in else ""}
                for u in auth.users(s)]
    id_table(pd.DataFrame(rows), ["User"])
    a1, a2 = st.columns(2)
    with a1:
        with st.form("user-add", clear_on_submit=True):
            st.markdown("**Add a user**")
            nu = st.text_input("User name")
            nd = st.text_input("Display name")
            nr = st.selectbox("Role", list(auth.ROLES), format_func=auth.ROLE_LABELS.get, index=2)
            npw = st.text_input("Password (at least 8 characters)", type="password")
            if st.form_submit_button("Add user"):
                try:
                    with Session(engine()) as s:
                        auth.create_user(s, nu, nd, nr, npw, by=f"human:{who}")
                        s.commit()
                    st.session_state["ops_message"] = f"User {nu.strip().lower()} added."
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
    with a2:
        names = [r["User"] for r in rows if r["User"] != who]
        if names:
            with st.form("user-change"):
                st.markdown("**Deactivate, reactivate or reset**")
                pick = st.selectbox("User", names)
                what = st.radio("Change", ["Deactivate", "Reactivate", "Reset password"], horizontal=True)
                rpw = st.text_input("New password (for a reset)", type="password")
                if st.form_submit_button("Apply"):
                    try:
                        with Session(engine()) as s:
                            if what == "Reset password":
                                auth.reset_password(s, pick, rpw, by=f"human:{who}")
                            else:
                                auth.set_active(s, pick, what == "Reactivate", by=f"human:{who}")
                            s.commit()
                        st.session_state["ops_message"] = f"{what} applied to {pick}."
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))


users_view()

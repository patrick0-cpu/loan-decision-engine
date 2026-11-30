import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from shared import (CONTEXT_KEY, engine, format_probability, page_layout, show_application,
                    show_oversight)

st.set_page_config(page_title="Officer review queue", page_icon="👤", layout="wide")
page_layout()

from loan_system import events  # noqa: E402
from loan_system import oversight  # noqa: E402
from loan_system import queue_priority  # noqa: E402
from loan_system.db import Application, ExtractedField, log  # noqa: E402
from loan_system.validation import GENERAL_REASONS  # noqa: E402
from loan_system.workflow import interrupted_after, interrupted_runs  # noqa: E402

DECISIONS = {"Approve": "approve", "Deny": "deny", "Request more information": "request_info"}
REC_LABELS = {"approve": "🟢 approve", "deny": "🔴 deny", "refer": "🟡 refer"}

st.title("Officer review queue")
st.caption("Decisions, approvals and interventions are recorded here as events; the worker "
           "(started by `python run.py`) applies them and carries out approved actions. Nothing is sent "
           "or booked from this page.")

if message := st.session_state.pop("review_message", None):
    st.success(message, icon="✅")

c1, c2 = st.columns([2, 1])
officer = c1.text_input("Your name *", key="officer-name").strip()
role = c2.radio("Role", list(oversight.ROLES), format_func=oversight.ROLE_LABELS.get,
                horizontal=True, key="officer-role")
st.caption("Roles are chosen here with your name. Real sign-in and authentication are planned, "
           "not built.")


def record(type_: str, payload: dict, app_id=None, message: str = "") -> None:
    events.record(engine(), events.new_event_id("ui"), type_, "dashboard", payload,
                  application_id=app_id, actor=f"human:{officer}" if officer else "dashboard")
    st.session_state["review_message"] = (message or f"Recorded: {type_.replace('_', ' ')}.") + \
        " The worker applies it on its next cycle."
    st.rerun()


# ------------------------------------------------------------------ interrupted runs
with Session(engine()) as s:
    stuck = [(a.id, a.applicant.full_name, a.current_step, last) for a, last in interrupted_runs(s)]
if stuck:
    st.subheader(f"Interrupted runs ({len(stuck)})")
    minutes = interrupted_after().total_seconds() / 60
    st.caption(f"Runs that stopped partway: still processing with no progress for {minutes:.0f} "
               "minutes. **Resume** continues from the first missing step; **Mark as stopped** "
               "closes the run as incomplete (reason INTERRUPTED).")
    st.dataframe(pd.DataFrame([{"Application": i, "Applicant": n, "Stopped at step": step,
                                "Last activity (UTC)": f"{t:%Y-%m-%d %H:%M}"}
                               for i, n, step, t in stuck]), hide_index=True, width="stretch")
    options = {f"#{i}: {n} (stopped at {step})": i for i, n, step, _ in stuck}
    picked = options[st.selectbox("Interrupted run", list(options))]
    b1, b2 = st.columns(2)
    if b1.button("Resume", type="primary"):
        if not officer:
            st.error("Enter your name first.")
        else:
            record("resume_run", {"application_id": picked, "officer": officer}, picked,
                   f"Resume of #{picked} recorded.")
    if b2.button("Mark as stopped"):
        if not officer:
            st.error("Enter your name first.")
        else:
            record("mark_stopped", {"application_id": picked, "officer": officer}, picked,
                   f"Stop of #{picked} recorded.")
    st.divider()

# ------------------------------------------------------------------ the queue
with Session(engine()) as s:
    items, ordering = queue_priority.build(s)
    rows = []
    for i in items:
        rec, score = i.app.current_recommendation, i.app.current_risk_score
        rows.append({
            "Application": i.app.id, "Applicant": i.app.applicant.full_name,
            "Tier": queue_priority.TIERS[i.tier], "Why": i.tier_reason,
            "Action needed": i.action_needed, "Role": oversight.ROLE_LABELS[i.role],
            "State": i.app.status, "Loan amount": i.app.loan_amount,
            "Recommendation": REC_LABELS.get(rec.recommendation, "") if rec else "",
            "Default probability": format_probability(score.default_probability) if score else "",
            "Critical flags": i.critical,
            "Waiting (h)": round(i.waiting.total_seconds() / 3600, 1),
            "Due in (h)": None if i.due_in is None else round(i.due_in.total_seconds() / 3600, 1),
            "Priority scores": ", ".join(f"{k} {v:.2f}" for k, v in i.scores.items()),
            "_senior": i.role == "senior_officer"})
    if not rows:
        st.info("No cases are waiting for a person. Submit an application on page 3, or drop a "
                "file into the inbox.")
        st.stop()
    table = pd.DataFrame(rows)

    st.subheader("Queue")
    st.caption(f"One queue for everything waiting for a person, **{ordering}**: tier first (Act "
               "now, Escalated, Review), then priority within the tier.")
    show = st.radio("Show", ["All", "Loan officer queue", "Senior officer queue"], horizontal=True)
    shown = table if show == "All" else table[table["_senior"] == (show == "Senior officer queue")]
    st.dataframe(shown.drop(columns=["_senior"]), hide_index=True, width="stretch",
                 column_config={"Loan amount": st.column_config.NumberColumn(format="%,.0f")})
    if shown.empty:
        st.info("Nothing in this part of the queue.")
        st.stop()

    labels = {f"#{r['Application']}: {r['Applicant']} · {r['Action needed']}": r["Application"]
              for _, r in shown.iterrows()}
    keys = list(labels)
    # A case opened from the Operations page (or a link) is preselected through the widget's own
    # state, so it stays selected across the rerun below (a changing index would reset it).
    preselect = st.session_state.pop("open_case", None)
    match = next((k for k in keys if labels[k] == preselect), None)
    if match is not None:
        st.session_state["case-pick"] = match
    if st.session_state.get("case-pick") not in keys:
        st.session_state.pop("case-pick", None)
    selected_id = labels[st.selectbox("Case to review", keys, key="case-pick")]
    if st.session_state.get(CONTEXT_KEY) != selected_id:
        st.session_state[CONTEXT_KEY] = selected_id  # the assistant answers about this one
        # When the case was opened, so review time can be measured (opened -> decision).
        log(s, "review", f"human:{officer}" if officer else "dashboard", "opened case",
            selected_id, role=role)
        s.commit()
        st.rerun()
    app = s.get(Application, selected_id)
    st.divider()
    show_application(app)
    st.divider()
    show_oversight(app)
    status = app.status
    rec = app.current_recommendation
    reason_options = list(dict.fromkeys(
        [f.code for f in app.current_flags] + (rec.reason_codes if rec else []) + GENERAL_REASONS))
    approve_hash = oversight.proposal(app, "approve")["content_hash"]
    snapshot_hash = app.current_snapshot.hash if app.current_snapshot else None
    denied_review = max((r for r in app.officer_reviews if r.decision == "denied"),
                        key=lambda r: r.id, default=None)
    notice_hash = (oversight.proposal(app, "deny", denied_review.reason_codes)["content_hash"]
                   if denied_review else None)
    failed_actions = [(o.action_id, o.action, o.idempotency_key) for o in app.outbox
                      if o.status == "failed"]
    field_options, any_verified = {}, False
    for d in sorted(app.documents, key=lambda d: d.id):
        for f in d.latest_fields().values():
            if f.extraction_model == "code" or f.method == "code":
                continue
            any_verified |= f.verified_by_human
            value = f.field_value if f.field_value is not None else "(not found)"
            field_options[(f"{d.doc_type} · {f.field_name} = {value} (page {f.source_page or '?'})"
                           + ("  ⚠️ needs review" if f.needs_review else "")
                           + ("  ✅ verified" if f.verified_by_human else ""))] = (f.id, f.field_value)

# ------------------------------------------------------------------ verification and re-run
if field_options and status in ("in_review", "escalated", "expired", "failed"):
    st.divider()
    st.subheader("Verify extracted fields")
    st.caption("Check a value against the document, then confirm it or enter the correct value. "
               "Then use **Re-run checks** to recalculate with it.")
    with st.form(f"verify-{selected_id}"):
        picked = st.selectbox("Field", list(field_options))
        corrected = st.text_input("Correct value (leave blank to confirm the value as extracted)")
        verify = st.form_submit_button("Confirm or correct field")
    if verify:
        if not officer:
            st.error("Enter your name to verify a field.")
        else:
            field_id, old_value = field_options[picked]
            new_value = corrected.strip() or old_value
            with Session(engine()) as s:
                f = s.get(ExtractedField, field_id)
                f.field_value, f.verified_by_human = new_value, True
                if new_value != old_value:
                    f.method = "officer"
                log(s, "field_verification", f"human:{officer}",
                    "corrected extracted field" if new_value != old_value
                    else "confirmed extracted field", selected_id, field_id=field_id,
                    document_id=f.document_id, field_name=f.field_name, old_value=old_value,
                    new_value=new_value)
                name = f.field_name
                s.commit()
            st.session_state["review_message"] = f"Field {name} recorded by {officer}."
            st.rerun()
    if any_verified and st.button("Re-run checks"):
        if not officer:
            st.error("Enter your name to re-run the checks.")
        else:
            record("rerun_checks", {"application_id": selected_id, "officer": officer},
                   selected_id, f"Re-run of #{selected_id} recorded.")

# ------------------------------------------------------------------ the decision
st.divider()
if status == "denied":
    st.subheader("Approve the adverse action notice")
    st.caption("The case was denied. The notice above (with the principal reasons) is sent only "
               "after its own approval.")
    if st.button("Approve and send the adverse action notice", type="primary"):
        if not officer:
            st.error("Enter your name first.")
        else:
            record("notice_approval", {"application_id": selected_id, "officer": officer,
                                       "role": role, "content_hash": notice_hash}, selected_id,
                   f"Notice approval for #{selected_id} recorded.")
elif status == "failed":
    st.subheader("Failed external actions")
    if failed_actions:
        st.caption("Retry sends the action again with the same idempotency key, so it can't "
                   "happen twice. The approval is checked again before sending.")
        for action_id, action, key in failed_actions:
            if st.button(f"Retry {action} ({key})", key=f"retry-{action_id}"):
                if not officer:
                    st.error("Enter your name first.")
                else:
                    record("retry_action", {"action_id": action_id, "officer": officer},
                           selected_id, "Retry recorded.")
    else:
        st.info("This run failed before a recommendation was ready. Re-run the checks above.")
else:
    st.subheader("Officer decision")
    if status in ("escalated", "awaiting_second_approval") and role != "senior_officer":
        st.warning("This case needs a senior officer. Choose the senior officer role to decide.",
                   icon="👥")
    with st.form(f"decision-{selected_id}", clear_on_submit=False):
        choice = st.radio("Decision *", list(DECISIONS), horizontal=True, index=None)
        reason_codes = st.multiselect("Reason codes (at least one required to deny)", reason_options)
        notes = st.text_area("Notes")
        submitted = st.form_submit_button("Record decision", type="primary")
    if submitted:
        errors = []
        if not officer:
            errors.append("Enter your name.")
        if choice is None:
            errors.append("Choose a decision.")
        if choice == "Deny" and not reason_codes:
            errors.append("A denial needs at least one reason code.")
        for e in errors:
            st.error(e)
        if not errors:
            record("review_decision", {
                "application_id": selected_id, "decision": DECISIONS[choice], "officer": officer,
                "role": role, "reason_codes": reason_codes, "notes": notes.strip() or None,
                "content_hash": approve_hash if DECISIONS[choice] == "approve" else None,
                "snapshot_hash": snapshot_hash}, selected_id,
                f"Decision ({choice.lower()}) for #{selected_id} recorded by {officer}.")

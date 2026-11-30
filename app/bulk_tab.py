"""Page 3's "Bulk intake" tab: upload many application sets, check them, start them."""
import time

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from loan_system import bulk
from loan_system import events
from loan_system.db import Control
from shared import engine, id_table


def _plan() -> dict:
    """The supervisor's limit and suggested number (its published state), or a fresh estimate."""
    with Session(engine()) as s:
        row = s.get(Control, "supervisor_state")
        state = dict(row.value) if row and row.value else {}
    if state and not state.get("stopped") and time.time() - state.get("heartbeat", 0) < 10:
        return {**(state.get("plan") or {}), "live": True}
    from loan_system import resources
    return {**resources.plan(engine()), "live": False}


def _record_selected(who_key: str) -> None:
    n = st.session_state.get("bulk-workers")
    who = (st.session_state.get(who_key) or "").strip() or "dashboard"
    events.record(engine(), events.new_event_id("ui"), "workers_selected", "dashboard",
                  {"n": int(n), "by": who}, actor=f"human:{who}" if who != "dashboard" else "dashboard")


def bulk_intake() -> None:
    st.markdown("Upload a **zip**, or several files at once, with one JSON per application in the "
                "inbox format (`event_id`, the intake form, and which file goes in each document "
                "slot) plus its documents. Nothing is processed until you press **Start processing**.")
    who = st.text_input("Your name *", key="bulk-name").strip()
    files = st.file_uploader("Application sets (zip, JSON and documents)", accept_multiple_files=True,
                             type=["zip", "json", "pdf", "png", "jpg", "jpeg"], key="bulk-files")
    if files and st.button("Stage the uploaded sets"):
        st.session_state["bulk-batch"] = bulk.stage(engine(), [(f.name, f.getvalue()) for f in files])
        st.rerun()
    batches = bulk.batches(engine())
    if not batches:
        st.caption("No staged batch yet.")
        return
    current = st.session_state.get("bulk-batch")
    if current not in batches:
        current = batches[0]
    current = st.selectbox("Batch", batches, index=batches.index(current), key="bulk-batch-pick")
    st.session_state["bulk-batch"] = current
    table = bulk.rows(engine(), current)
    df = pd.DataFrame([{"Application": r["name"], "Event": r["event_id"], "Pay stub": r["pay_stub"],
                        "Bank statement": r["bank_statement"],
                        "Check": "valid" if r["staged_status"] in ("staged", "submitted") else r["staged_status"],
                        "Reason": "; ".join(r["problems"]), "Status": r["progress"],
                        "Case": r["application_id"] or ""} for r in table])
    id_table(df, ["Event", "Case", "Pay stub", "Bank statement"])
    s = bulk.summary(table)
    st.caption(f"{s['staged']} staged · {s['done']} done · {s['in_progress']} in progress · "
               f"{s['waiting']} waiting · {s['failed']} failed")

    plan = _plan()
    limit = int(plan.get("limit") or 1)
    suggested = min(int(plan.get("suggested") or 1), limit)
    if "bulk-workers" not in st.session_state or st.session_state["bulk-workers"] > limit:
        st.session_state["bulk-workers"] = suggested
    st.number_input(f"Application workers for this run (1 to {limit}, the current limit)",
                    min_value=1, max_value=limit, step=1, key="bulk-workers",
                    on_change=_record_selected, args=("bulk-name",))
    st.caption(f"Suggested: {plan.get('suggested_reason', '')}."
               + ("" if plan.get("live") else " The supervisor isn't running; start it with "
                  "`python run.py` to process the applications."))
    n = int(st.session_state["bulk-workers"])
    c1, c2, c3, c4 = st.columns(4)
    staged = [r for r in table if r["staged_status"] == "staged"]
    if c1.button("Start processing", type="primary", disabled=not staged):
        if not who:
            st.error("Enter your name first.")
        else:
            st.session_state["bulk-msg"] = f"{bulk.start(engine(), current, n, who)} application(s) submitted."
            st.rerun()
    if c2.button("Run again (whole batch)", disabled=not any(r["staged_status"] == "submitted" for r in table)):
        if not who:
            st.error("Enter your name first.")
        else:
            st.session_state["bulk-msg"] = f"{bulk.run_again(engine(), current, n, who)} application(s) submitted again."
            st.rerun()
    if c3.button("Remove staged sets", disabled=not any(r["staged_status"] != "submitted" for r in table)):
        bulk.remove_staged(engine(), current)
        st.rerun()
    if c4.button("Clear batch"):
        bulk.clear_batch(engine(), current)
        st.session_state.pop("bulk-batch", None)
        st.rerun()
    if msg := st.session_state.pop("bulk-msg", None):
        st.success(msg)

    one = {f"{r['name']} · {r['event_id']}" + ("" if r["staged_status"] in ("staged", "submitted")
                                                    else f" ({r['staged_status']})"): r for r in table}
    if one:
        pick = st.selectbox("One application", list(one), key="bulk-one")
        r = one[pick]
        b1, b2, b3 = st.columns(3)
        if r["staged_status"] != "submitted" and b1.button("Remove this set"):
            bulk.remove(engine(), r["id"])
            st.rerun()
        if r["staged_status"] == "submitted" and b2.button("Run this one again"):
            if not who:
                st.error("Enter your name first.")
            else:
                bulk.run_again(engine(), current, n, who, row_ids=[r["id"]])
                st.rerun()
        if r["application_id"] and b3.button(f"Open case #{r['application_id']} on page 4"):
            st.session_state["open_case"] = int(r["application_id"])
            st.switch_page("pages/4_Officer_review_queue.py")
    if st.button("Refresh progress"):
        st.rerun()

import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shared import (CONTEXT_KEY, engine, historical, llm_status, no_model_warning, page_layout,
                    scorer, show_application)

st.set_page_config(page_title="Score an applicant", page_icon="📝", layout="wide")
page_layout()

from pathlib import Path  # noqa: E402

from loan_system import events  # noqa: E402
from loan_system import settings  # noqa: E402
from loan_system.db import Applicant, Application, Event  # noqa: E402
from loan_system.documents import MAX_BYTES  # noqa: E402
from loan_system.workflow import PROFILE  # noqa: E402

st.title("Score an applicant")
st.caption("Neither are "
           "employment experience or credit history length, which track age closely and were "
           "removed from the model. The result is a recommendation for a loan officer, never a "
           "decision.")

model = scorer()
if model is None:
    no_model_warning()
    st.stop()


def options(column: str) -> list[str]:
    return sorted(historical(clean=True)[column].dropna().unique())


def default(column):
    return existing[2].get(column) if existing else None


def index_of(values, column):
    return values.index(default(column)) if default(column) in values else None



from shared import emergency_state, user_can  # noqa: E402

# The form follows the role table and the emergency stop (hidden or disabled, and refused below).
can_submit = user_can("submit") and emergency_state() is None

tab_one, tab_bulk = st.tabs(["One application", "Bulk intake"])
with tab_bulk:  # rendered first, so the form tab's st.stop() calls never hide it
    from shared import bulk_intake
    bulk_intake()


with tab_one:
    kind = st.radio("Applicant", ["New applicant", "Existing applicant"], horizontal=True,
                    key="applicant-kind")
    existing = None  # (id, name, profile dict) of the chosen returning applicant
    if kind == "Existing applicant":
        query = st.text_input("Search by name", key="applicant-search").strip()
        with Session(engine()) as s:
            stmt = select(Applicant).order_by(Applicant.full_name, Applicant.id)
            if query:
                stmt = stmt.where(func.lower(Applicant.full_name).contains(query.lower()))
            matches = s.scalars(stmt.limit(50)).all()
            choices = {f"#{a.id}: {a.full_name} (created {a.created_at:%Y-%m-%d}, "
                       f"{len(a.applications)} earlier application(s))":
                       (a.id, a.full_name, {col: getattr(a, col) for col in PROFILE}
                        | {"previous_defaults": a.previous_defaults}) for a in matches}
        if not choices:
            st.info("No applicant matches that name. Choose *New applicant* to add one.")
            st.stop()
        existing = choices[st.selectbox("Applicant", list(choices), key="applicant-pick")]
        st.caption("The form starts from this applicant's latest profile. Update anything that has "
                   "changed; the new application is linked to the same applicant.")


    form_key = f"applicant-{existing[0]}" if existing else "applicant-new"
    with st.form(form_key):
        if existing:
            full_name = existing[1]
            st.markdown(f"**Applicant #{existing[0]}: {existing[1]}**")
        else:
            full_name = st.text_input("Applicant name *")
        a, b, c = st.columns(3)
        with a:
            st.markdown("**Applicant**")
            person_income = st.number_input("Annual income *", min_value=1.0,
                                            value=default("annual_income"), step=1000.0,
                                            format="%.0f")
            educations, homes = options("person_education"), options("person_home_ownership")
            person_education = st.selectbox("Education *", educations,
                                            index=index_of(educations, "education"))
            person_home_ownership = st.selectbox("Home ownership *", homes,
                                                 index=index_of(homes, "home_ownership"))
        with b:
            st.markdown("**Loan**")
            loan_amnt = st.number_input("Loan amount *", min_value=1.0, value=None, step=500.0,
                                        format="%.0f")
            loan_intent = st.selectbox("Loan intent *", options("loan_intent"), index=None)
            loan_int_rate = st.number_input("Interest rate (% per year) *", min_value=0.0,
                                            max_value=100.0, value=None, step=0.25, format="%.2f")
            loan_percent_income = st.number_input(
                "Loan as share of income (optional)", min_value=0.0, max_value=10.0, value=None,
                step=0.01, format="%.2f",
                help="As reported on the application, for example 0.25. Leave blank to use the "
                     "calculated loan / income; the consistency check is then skipped.")
            term_months = st.number_input("Loan term in months (optional)", min_value=1,
                                          max_value=480, value=None, step=12,
                                          help="Leave blank to assume 36 months.")
        with c:
            st.markdown("**Credit**")
            credit_score = st.number_input("Credit score *", min_value=300, max_value=850,
                                           value=default("credit_score"), step=1)
            previous_default = st.radio("Previous loan default on file *", ["No", "Yes"],
                                        horizontal=True, index=1 if default("previous_defaults") else 0,
                                        help="Used by the rule check only, not by the model.")
        st.markdown("**Documents** (PDF, PNG or JPG, up to "
                    f"{MAX_BYTES // (1024 * 1024)} MB each). Both are required; without them the "
                    "application stops at the completeness check.")
        d1, d2 = st.columns(2)
        pay_stub = d1.file_uploader("Pay stub *", type=["pdf", "png", "jpg", "jpeg"])
        bank_statement = d2.file_uploader("Bank statement *", type=["pdf", "png", "jpg", "jpeg"])
        submitted = st.form_submit_button("Submit the application", type="primary",
                                          disabled=not can_submit)

    ok, model_name = llm_status()
    if ok:
        st.caption(f"LLM steps use **{model_name}** on the school server.")
    else:
        st.warning("The LLM server is unavailable. Applications are still saved with calculations, "
                   "rule checks and the risk score, and marked LLM_UNAVAILABLE for review.", icon="⚠️")

    if not can_submit:
        st.info("Submitting is disabled: " + ("the emergency stop is on." if emergency_state()
                                              else "your role can read but not submit applications."))
    if submitted and not can_submit:
        st.error("Not allowed now.")
        submitted = False
    if submitted:
        form = dict(full_name=(full_name or "").strip(), person_income=person_income,
                    person_education=person_education,
                    person_home_ownership=person_home_ownership, loan_amnt=loan_amnt,
                    loan_intent=loan_intent, loan_int_rate=loan_int_rate,
                    loan_percent_income=loan_percent_income, term_months=term_months,
                    credit_score=credit_score,
                    previous_loan_defaults_on_file=previous_default)
        optional = {"loan_percent_income", "term_months"}
        missing = [k for k, v in form.items() if k not in optional and v in (None, "")]
        if missing:
            st.error("Please fill in: " + ", ".join(k.replace("_", " ") for k in missing))
        else:
            # The dashboard only records the event; the worker runs the workflow (rule 16).
            event_id = events.new_event_id("web")
            staged = settings.inbox_dir() / "staged" / event_id
            staged.mkdir(parents=True, exist_ok=True)
            documents = {}
            for doc_type, f in (("pay_stub", pay_stub), ("bank_statement", bank_statement)):
                if f is not None:
                    path = staged / f"{doc_type}-{Path(f.name).name}"
                    path.write_bytes(f.getvalue())
                    documents[doc_type] = str(path)
            events.record(engine(), event_id, "application_submitted", "dashboard",
                          {"form": form, "documents": documents,
                           "applicant_id": existing[0] if existing else None,
                           "submitted_by": st.session_state["user"]["username"]},
                          actor=f"human:{st.session_state['user']['username']}")
            st.session_state["submitted_event_id"] = event_id
            st.session_state.pop("scored_app_id", None)

    event_id = st.session_state.get("submitted_event_id")
    if event_id and st.session_state.get("scored_app_id") is None:
        with Session(engine()) as s:
            ev = s.scalars(select(Event).where(Event.event_id == event_id)).first()
            app = s.scalars(select(Application).where(Application.source_event_id == event_id)).first()
            state = ev.status if ev else "unknown"
            app_info = (app.id, app.status, app.current_step) if app else None
        if app_info and app_info[1] not in ("submitted", "processing"):
            st.session_state["scored_app_id"] = app_info[0]
        else:
            st.info(f"Submitted as event `{event_id}`. The worker runs the workflow "
                    f"(event {state}" + (f", application #{app_info[0]} at step "
                                         f"{app_info[2]}" if app_info else "") +
                    "). Start the system with `python run.py` if it isn't running.", icon="⏳")
            if st.button("Refresh"):
                st.rerun()

    app_id = st.session_state.get("scored_app_id")
    st.session_state[CONTEXT_KEY] = app_id  # the assistant answers about the application on screen
    if app_id is not None:
        st.divider()
        with Session(engine()) as s:
            app = s.get(Application, app_id)
            if app is not None:
                show_application(app)

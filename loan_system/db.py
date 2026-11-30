"""Database models and helpers for the loan decision system (SQLite via SQLAlchemy 2.0)."""
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import (JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Integer,
                        String, Text, create_engine, event, inspect, make_url, text)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "sqlite:///loans.db"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------------------- run ids
# One run id per workflow run (new, resume, re-run) and per worker action. Every row created
# while a run is active gets it automatically (see the before_insert listener below).
_RUN_ID: ContextVar[Optional[str]] = ContextVar("run_id", default=None)


def new_run_id() -> str:
    return uuid.uuid4().hex


def current_run_id() -> Optional[str]:
    return _RUN_ID.get()


@contextmanager
def run_context(run_id: Optional[str] = None):
    """Make run_id the active run for everything written inside the block."""
    token = _RUN_ID.set(run_id or new_run_id())
    try:
        yield _RUN_ID.get()
    finally:
        _RUN_ID.reset(token)


class UTCDateTime(TypeDecorator):
    """Stores datetimes as UTC and always returns them timezone-aware.

    SQLite has no timezone support, so values come back naive without this.
    """
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetime given; use timezone-aware UTC datetimes")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


def _in(column: str, values: tuple[str, ...]) -> CheckConstraint:
    quoted = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({quoted})", name=f"ck_{column}")


def _run_col():
    return mapped_column(String(40), index=True, nullable=True)


class HistoricalLoan(Base):
    """Mirrors the table created by load_data.py. create_all() leaves it untouched."""
    __tablename__ = "historical_loans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_age: Mapped[Optional[float]] = mapped_column(Float)
    person_gender: Mapped[Optional[str]] = mapped_column(Text)
    person_education: Mapped[Optional[str]] = mapped_column(Text)
    person_income: Mapped[Optional[float]] = mapped_column(Float)
    person_emp_exp: Mapped[Optional[int]] = mapped_column(Integer)
    person_home_ownership: Mapped[Optional[str]] = mapped_column(Text)
    loan_amnt: Mapped[Optional[float]] = mapped_column(Float)
    loan_intent: Mapped[Optional[str]] = mapped_column(Text)
    loan_int_rate: Mapped[Optional[float]] = mapped_column(Float)
    loan_percent_income: Mapped[Optional[float]] = mapped_column(Float)
    cb_person_cred_hist_length: Mapped[Optional[float]] = mapped_column(Float)
    credit_score: Mapped[Optional[int]] = mapped_column(Integer)
    previous_loan_defaults_on_file: Mapped[Optional[str]] = mapped_column(Text)
    loan_status: Mapped[Optional[int]] = mapped_column(Integer)


class Applicant(Base):
    """Age and gender are stored for fairness checks only, never as model features."""
    __tablename__ = "applicants"

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    age: Mapped[Optional[int]] = mapped_column(Integer)
    gender: Mapped[Optional[str]] = mapped_column(String(50))
    education: Mapped[Optional[str]] = mapped_column(String(100))
    annual_income: Mapped[float] = mapped_column(Float)
    employment_years: Mapped[Optional[int]] = mapped_column(Integer)
    home_ownership: Mapped[Optional[str]] = mapped_column(String(50))
    credit_score: Mapped[Optional[int]] = mapped_column(Integer)
    credit_history_years: Mapped[Optional[float]] = mapped_column(Float)
    previous_defaults: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    applications: Mapped[list["Application"]] = relationship(back_populates="applicant")


# Every state the state machine knows (state_machine.py holds the transitions).
APPLICATION_STATUSES = ("submitted", "processing", "in_review", "escalated",
                        "awaiting_second_approval", "approved", "denied", "actions_pending",
                        "completed", "pending_applicant", "stopped_incomplete", "expired",
                        "failed")


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (_in("status", APPLICATION_STATUSES),)

    id: Mapped[int] = mapped_column(primary_key=True)
    applicant_id: Mapped[int] = mapped_column(ForeignKey("applicants.id"))
    loan_amount: Mapped[float] = mapped_column(Float)
    loan_intent: Mapped[Optional[str]] = mapped_column(String(50))
    interest_rate: Mapped[Optional[float]] = mapped_column(Float)
    term_months: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="submitted")
    current_step: Mapped[Optional[str]] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Phase 3: the latest run, when the case entered its current state, and the event that
    # created it (an inbox file or page 3).
    current_run_id: Mapped[Optional[str]] = mapped_column(String(40))
    status_changed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    source_event_id: Mapped[Optional[str]] = mapped_column(String(100))

    applicant: Mapped[Applicant] = relationship(back_populates="applications")
    documents: Mapped[list["Document"]] = relationship(back_populates="application")
    calculations: Mapped[list["Calculation"]] = relationship(back_populates="application")
    flags: Mapped[list["Flag"]] = relationship(back_populates="application")
    risk_scores: Mapped[list["RiskScore"]] = relationship(back_populates="application")
    recommendations: Mapped[list["Recommendation"]] = relationship(back_populates="application")
    officer_reviews: Mapped[list["OfficerReview"]] = relationship(back_populates="application")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="application")
    snapshots: Mapped[list["Snapshot"]] = relationship(back_populates="application")
    approvals: Mapped[list["Approval"]] = relationship(back_populates="application")
    outbox: Mapped[list["OutboxAction"]] = relationship(back_populates="application")

    # An evaluation is the initial workflow or one "Re-run checks" after an officer's
    # correction. Re-runs add new rows and keep the old ones, so views and tools read the
    # current evaluation only. (A Resume continues the same evaluation with a new run_id.)
    RERUN_STEP, RERUN_STARTED = "rerun_checks", "re-run checks started"

    def run_start(self) -> Optional["AuditLog"]:
        """The audit row that started the latest re-run, or None for the initial run."""
        starts = [a for a in self.audit_logs
                  if a.step == self.RERUN_STEP and a.action == self.RERUN_STARTED]
        return max(starts, key=lambda a: a.id) if starts else None

    def _in_run(self, rows):
        start = self.run_start()
        return [r for r in rows if start is None or r.created_at >= start.created_at]

    def run_audit(self) -> list["AuditLog"]:
        start = self.run_start()
        return sorted((a for a in self.audit_logs if start is None or a.id > start.id),
                      key=lambda a: a.id)

    @property
    def current_calculations(self) -> list["Calculation"]:
        return sorted(self._in_run(self.calculations), key=lambda c: c.id)

    @property
    def current_flags(self) -> list["Flag"]:
        return sorted(self._in_run(self.flags), key=lambda f: f.id)

    @property
    def current_risk_score(self) -> Optional["RiskScore"]:
        rows = self._in_run(self.risk_scores)
        return max(rows, key=lambda r: r.id) if rows else None

    @property
    def current_recommendation(self) -> Optional["Recommendation"]:
        """The official recommendation of the current evaluation (unofficial records excluded)."""
        rows = [r for r in self._in_run(self.recommendations) if r.official is not False]
        return max(rows, key=lambda r: r.id) if rows else None

    @property
    def current_snapshot(self) -> Optional["Snapshot"]:
        rows = self._in_run(self.snapshots)
        return max(rows, key=lambda r: r.created_at) if rows else None


class Document(Base):
    """File location only, not the file itself. The SHA-256 proves later that the file on disk
    is the one that was reviewed."""
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    doc_type: Mapped[str] = mapped_column(String(50))
    storage_path: Mapped[str] = mapped_column(String(500))
    original_filename: Mapped[Optional[str]] = mapped_column(String(300))
    mime_type: Mapped[Optional[str]] = mapped_column(String(100))
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    uploaded_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="documents")
    extracted_fields: Mapped[list["ExtractedField"]] = relationship(back_populates="document")

    def latest_fields(self) -> dict[str, "ExtractedField"]:
        """The newest row per field name (a re-run adds a recomputed annual_income row)."""
        out: dict[str, ExtractedField] = {}
        for f in sorted(self.extracted_fields, key=lambda f: f.id):
            out[f.field_name] = f
        return out


class ExtractedField(Base):
    """Extracted values, plus fields computed by code from them (e.g. annual income)."""
    __tablename__ = "extracted_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    field_name: Mapped[str] = mapped_column(String(100))
    field_value: Mapped[Optional[str]] = mapped_column(Text)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    source_page: Mapped[Optional[int]] = mapped_column(Integer)
    verified_by_human: Mapped[bool] = mapped_column(Boolean, default=False)
    extraction_model: Mapped[Optional[str]] = mapped_column(String(100))
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    method: Mapped[Optional[str]] = mapped_column(String(20))  # text, ocr, vision, officer, code
    run_id: Mapped[Optional[str]] = _run_col()

    document: Mapped[Document] = relationship(back_populates="extracted_fields")


class Calculation(Base):
    __tablename__ = "calculations"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    metric: Mapped[str] = mapped_column(String(100))
    value: Mapped[Optional[float]] = mapped_column(Float)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    code_used: Mapped[Optional[str]] = mapped_column(Text)
    assumptions: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="calculations")


FLAG_SOURCES = ("rule", "pattern", "consistency", "document", "guard")


class Flag(Base):
    __tablename__ = "flags"
    __table_args__ = (_in("source", FLAG_SOURCES),
                      _in("severity", ("info", "warning", "critical")))

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    code: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(20))
    severity: Mapped[str] = mapped_column(String(20))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="flags")


class RiskScore(Base):
    __tablename__ = "risk_scores"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    model_version: Mapped[str] = mapped_column(String(100))
    default_probability: Mapped[float] = mapped_column(Float)
    contributions: Mapped[dict[str, float]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="risk_scores")


class Recommendation(Base):
    """A suggestion for the officer. Never a final decision."""
    __tablename__ = "recommendations"
    __table_args__ = (_in("recommendation", ("approve", "deny", "refer")),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    recommendation: Mapped[str] = mapped_column(String(20))
    reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    passed_validation: Mapped[Optional[bool]] = mapped_column(Boolean)
    marked_for_additional_review: Mapped[bool] = mapped_column(Boolean, default=False)
    review_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    explanation: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Which decision mode produced it, whether it is the official one, and the snapshot it
    # started from.
    mode: Mapped[Optional[str]] = mapped_column(String(20))
    official: Mapped[Optional[bool]] = mapped_column(Boolean, default=True)
    snapshot_hash: Mapped[Optional[str]] = mapped_column(String(64))
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="recommendations")


class OfficerReview(Base):
    """The only place a final decision is recorded."""
    __tablename__ = "officer_reviews"
    __table_args__ = (_in("decision", ("approved", "denied", "request_info")),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    officer_name: Mapped[str] = mapped_column(String(200))
    decision: Mapped[str] = mapped_column(String(20))
    reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    role: Mapped[Optional[str]] = mapped_column(String(30))  # loan_officer, senior_officer
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="officer_reviews")


class AuditLog(Base):
    """Append-only. Rows are never updated or deleted."""
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[Optional[int]] = mapped_column(ForeignKey("applications.id"))
    step: Mapped[str] = mapped_column(String(100))
    actor: Mapped[str] = mapped_column(String(200))  # code, model, tool, kev, human:<name>
    action: Mapped[str] = mapped_column(String(200))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[Optional[str]] = _run_col()
    trace_id: Mapped[Optional[str]] = mapped_column(String(40))

    application: Mapped[Optional[Application]] = relationship(back_populates="audit_logs")


# ----------------------------------------------------------------------------- phase 3 tables

EVENT_STATUSES = ("pending", "processing", "done", "rejected", "failed")


class Event(Base):
    """Everything that can change a case arrives as an event; the worker applies it."""
    __tablename__ = "events"
    __table_args__ = (_in("status", EVENT_STATUSES),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(120), unique=True)  # from the source
    type: Mapped[str] = mapped_column(String(50))
    source: Mapped[str] = mapped_column(String(50))  # inbox, dashboard, timer, receiver
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    application_id: Mapped[Optional[int]] = mapped_column(ForeignKey("applications.id"))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    processed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    error: Mapped[Optional[str]] = mapped_column(Text)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    last_duplicate_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    run_id: Mapped[Optional[str]] = _run_col()
    worker_id: Mapped[Optional[str]] = mapped_column(String(40))  # the worker that claimed it


class User(Base):
    """A person who signs in to the dashboard, with the role that says what they may do. Only a
    salted scrypt hash of the password is stored (rule 29)."""
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(80), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(30))
    password_hash: Mapped[str] = mapped_column(String(200))
    salt: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_sign_in: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class StagedApplication(Base):
    """An application set uploaded on page 3's bulk intake, waiting for Start (or started). Staging
    creates no application and no event; rows and files are removed only by "Clear batch"."""
    __tablename__ = "staged_applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(40), index=True)
    base_event_id: Mapped[str] = mapped_column(String(120))     # the event_id in the set's JSON
    run_number: Mapped[int] = mapped_column(Integer, default=1)  # "Run again" makes run 2, 3, ...
    event_id: Mapped[str] = mapped_column(String(140))          # base, or <base>-run<N>
    full_name: Mapped[Optional[str]] = mapped_column(String(200))
    form: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    documents: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # slot -> staged path
    problems: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="staged")  # staged, invalid, duplicate, submitted
    max_workers: Mapped[Optional[int]] = mapped_column(Integer)
    application_id: Mapped[Optional[int]] = mapped_column(ForeignKey("applications.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)


class Snapshot(Base):
    """The shared facts of one run (after the EBM score). Both decision modes read only this."""
    __tablename__ = "snapshots"

    snapshot_id: Mapped[str] = mapped_column(String(40), primary_key=True,
                                             default=lambda: uuid.uuid4().hex)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    run_id: Mapped[Optional[str]] = _run_col()
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    application: Mapped[Application] = relationship(back_populates="snapshots")


class Approval(Base):
    """A human approval of one external action, bound to its target, content and expiry."""
    __tablename__ = "approvals"
    __table_args__ = (_in("decision", ("approved", "rejected")),)

    approval_id: Mapped[str] = mapped_column(String(40), primary_key=True,
                                             default=lambda: uuid.uuid4().hex)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    action: Mapped[str] = mapped_column(String(50))   # book_loan, send_notice
    target: Mapped[str] = mapped_column(String(50))   # core_banking, notice_service
    content_hash: Mapped[str] = mapped_column(String(64))
    decided_by: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(30))
    decision: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    expired_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    invalidated_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    invalid_reason: Mapped[Optional[str]] = mapped_column(Text)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="approvals")


OUTBOX_STATUSES = ("pending", "sending", "unconfirmed", "confirmed", "failed", "cancelled", "blocked")


class OutboxAction(Base):
    """An approved external action waiting to be sent, sent, or confirmed."""
    __tablename__ = "outbox"
    __table_args__ = (_in("status", OUTBOX_STATUSES),)

    action_id: Mapped[str] = mapped_column(String(40), primary_key=True,
                                           default=lambda: uuid.uuid4().hex)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    action: Mapped[str] = mapped_column(String(50))
    target: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    content_hash: Mapped[str] = mapped_column(String(64))
    approval_id: Mapped[str] = mapped_column(ForeignKey("approvals.approval_id"))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lookups: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    run_id: Mapped[Optional[str]] = _run_col()

    application: Mapped[Application] = relationship(back_populates="outbox")


class KevJudgment(Base):
    """One Kev answer: one row per keyword (a choice question gives one row per option)."""
    __tablename__ = "kev_judgments"
    __table_args__ = (_in("purpose", ("decision", "priority")),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    run_id: Mapped[Optional[str]] = _run_col()
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(20))
    keyword: Mapped[str] = mapped_column(String(80))
    question: Mapped[str] = mapped_column(Text)
    options: Mapped[Optional[Any]] = mapped_column(JSON)
    scores: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # what Kev returned
    score: Mapped[Optional[float]] = mapped_column(Float)              # this keyword's score
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float)


class Control(Base):
    """Worker controls set through events (for example: sending paused)."""
    __tablename__ = "controls"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[Optional[str]] = mapped_column(String(200))


@event.listens_for(AuditLog, "before_update")
@event.listens_for(AuditLog, "before_delete")
def _audit_log_is_append_only(mapper, connection, target):
    raise PermissionError("audit_log rows are append-only and cannot be updated or deleted")


@event.listens_for(Base, "before_insert", propagate=True)
def _stamp_run_id(mapper, connection, target):
    """Every row created while a run is active carries that run's id."""
    if hasattr(target, "run_id") and getattr(target, "run_id", None) is None:
        target.run_id = current_run_id()
    if isinstance(target, AuditLog) and target.trace_id is None:
        try:
            from loan_system.tracing import current_trace_id
            target.trace_id = current_trace_id()
        except Exception:  # tracing is optional and must never break a write
            pass


# ----------------------------------------------------------------------------- engine

def _resolve_url(url: str) -> str:
    """Make a relative SQLite path relative to the project root, not the current folder."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, "", ":memory:"):
        path = Path(parsed.database)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        parsed = parsed.set(database=str(path.resolve()))
    return parsed.render_as_string(hide_password=False)


def _upgrade_document_tables(engine: Engine) -> None:
    """Phase 2 added columns to documents and extracted_fields. SQLite can't add them in place
    cleanly, so the two tables are recreated, but only while both are empty. Rows in any other
    table are never touched."""
    insp = inspect(engine)
    have = {c["name"] for c in insp.get_columns("documents")}
    have_fields = {c["name"] for c in insp.get_columns("extracted_fields")}
    if {"sha256", "page_count"} <= have and {"needs_review", "extraction_model"} <= have_fields:
        return
    with engine.begin() as conn:
        counts = {t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar()
                  for t in ("documents", "extracted_fields")}
        if any(counts.values()):
            raise RuntimeError(
                f"documents/extracted_fields need new columns but hold rows {counts}. "
                "They are only recreated when empty; migrate them by hand.")
        conn.execute(text("DROP TABLE extracted_fields"))
        conn.execute(text("DROP TABLE documents"))
    Base.metadata.create_all(engine, tables=[Document.__table__, ExtractedField.__table__])


def _add_missing_columns(engine: Engine) -> None:
    """Columns added after a table was created. ADD COLUMN keeps every existing row as it is
    (the new column is NULL or its default), so it is safe on a table that holds data."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} " \
                      f"{col.type.compile(engine.dialect)}"
                if col.name == "official":
                    ddl += " DEFAULT 1"
                conn.execute(text(ddl))
                if col.index:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table.name}_{col.name} "
                                      f"ON {table.name} ({col.name})"))


def _referencing_tables(engine: Engine, table: str) -> list[str]:
    insp = inspect(engine)
    return [t for t in insp.get_table_names()
            if any(fk["referred_table"] == table for fk in insp.get_foreign_keys(t))]


def _check_values(sql: str, column: str) -> Optional[list[str]]:
    m = re.search(rf"CHECK \({column} IN \(([^)]*)\)\)", sql)
    return None if m is None else re.findall(r"'([^']*)'", m.group(1))


def _update_in_checks(engine: Engine, url: str) -> None:
    """Bring each `column IN (...)` CHECK constraint up to the model's list of values.

    Rule 24: a table is recreated only if it and every table referencing it are empty. When
    that isn't the case and the new list only adds values (so every existing row still
    satisfies it), the constraint is widened in place with SQLite's documented writable_schema
    procedure: no row is touched, a backup of the file is taken first, and an integrity check
    runs after. Narrowing a constraint on a table that holds data is refused."""
    wanted = {"applications": ("status", APPLICATION_STATUSES), "flags": ("source", FLAG_SOURCES),
              "outbox": ("status", OUTBOX_STATUSES)}
    for table, (column, values) in wanted.items():
        with engine.connect() as conn:
            sql = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"),
                               {"t": table}).scalar()
        old = _check_values(sql or "", column)
        if old is None or list(old) == list(values):
            continue
        tables = [table] + _referencing_tables(engine, table)
        with engine.connect() as conn:
            counts = {t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar() for t in tables}
        if not any(counts.values()):
            with engine.begin() as conn:
                conn.execute(text(f"DROP TABLE {table}"))
            Base.metadata.create_all(engine, tables=[Base.metadata.tables[table]])
            continue
        if not set(old) <= set(values):
            raise RuntimeError(f"{table}.{column} constraint would drop values {set(old) - set(values)} "
                               f"while tables hold rows {counts}; migrate by hand.")
        db_path = Path(make_url(url).database)
        backup = db_path.with_name(f"{db_path.stem}.pre-migration-"
                                   f"{utcnow():%Y%m%dT%H%M%SZ}{db_path.suffix}")
        raw = engine.raw_connection()
        try:
            raw.cursor().execute("VACUUM INTO ?", (str(backup),))
        finally:
            raw.close()
        old_clause = re.search(rf"CHECK \({column} IN \([^)]*\)\)", sql).group(0)
        new_clause = f"CHECK ({column} IN ({', '.join(repr(v) for v in values)}))"
        raw = engine.raw_connection()
        try:
            cur = raw.cursor()
            version = cur.execute("PRAGMA schema_version").fetchone()[0]
            cur.execute("PRAGMA writable_schema=ON")
            cur.execute("UPDATE sqlite_master SET sql = replace(sql, ?, ?) "
                        "WHERE type='table' AND name=?", (old_clause, new_clause, table))
            cur.execute(f"PRAGMA schema_version={version + 1}")
            cur.execute("PRAGMA writable_schema=OFF")
            raw.commit()
            check = cur.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"integrity check after widening {table}: {check}; "
                                   f"restore from {backup}")
        finally:
            raw.close()
        engine.dispose()  # other pooled connections must reload the schema


def get_engine() -> Engine:
    load_dotenv(PROJECT_ROOT / ".env")
    url = _resolve_url(os.getenv("DATABASE_URL") or DEFAULT_URL)
    is_sqlite = url.startswith("sqlite")

    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30}
                           if is_sqlite else {})

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    Base.metadata.create_all(engine)
    _upgrade_document_tables(engine)
    _add_missing_columns(engine)
    if is_sqlite:
        _update_in_checks(engine, url)
        # The ORM guard above can be bypassed with raw SQL; these triggers cannot.
        with engine.begin() as conn:
            for op in ("UPDATE", "DELETE"):
                conn.execute(text(
                    f"CREATE TRIGGER IF NOT EXISTS audit_log_no_{op.lower()} "
                    f"BEFORE {op} ON audit_log "
                    f"BEGIN SELECT RAISE(ABORT, 'audit_log rows are append-only'); END"))
    return engine


def database_path(engine: Engine) -> Path:
    return Path(engine.url.database)


def load_historical(engine: Engine, clean: bool = True) -> pd.DataFrame:
    """Read historical_loans. With clean=True, keep only rows with no previous default."""
    help_msg = "Run `python load_data.py` from the project folder to load the dataset."
    if not inspect(engine).has_table("historical_loans"):
        raise RuntimeError(f"The historical_loans table is missing. {help_msg}")

    query = "SELECT * FROM historical_loans"
    if clean:
        query += " WHERE LOWER(TRIM(previous_loan_defaults_on_file)) = 'no'"
    with engine.connect() as conn:
        df = pd.read_sql(text(query), conn)

    if df.empty:
        raise RuntimeError(f"The historical_loans table is empty. {help_msg}")
    return df


def log(session: Session, step: str, actor: str, action: str,
        application_id: Optional[int] = None, **details) -> AuditLog:
    """Add an audit_log row to the session. The caller commits."""
    entry = AuditLog(application_id=application_id, step=step, actor=actor, action=action,
                     details=details)
    try:  # the trace id of the span this row was written in (None when tracing is off)
        from loan_system.tracing import current_trace_id
        entry.trace_id = current_trace_id()
    except Exception:  # noqa: BLE001 - tracing never breaks logging
        pass
    session.add(entry)
    return entry

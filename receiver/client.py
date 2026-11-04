"""Client interface of the simulated receiver: send_notice, book_loan, lookup.

Every request carries an idempotency key. A key already processed returns the original result
and has no second effect. Failure injection (set_faults) can fail the next N requests, add a
delay, or process a request but lose its confirmation: the effect happens and the caller gets
a timeout, which is the case the outbox's lookup-before-retry exists for.
"""
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from sqlalchemy import JSON, Float, Integer, String, create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = {"send_notice": "notice_service", "book_loan": "core_banking"}


class ReceiverError(Exception):
    """The receiver refused or failed the request; nothing was processed."""


class ReceiverTimeout(Exception):
    """No confirmation arrived. The request may or may not have been processed: use lookup()."""


class _Base(DeclarativeBase):
    pass


class Processed(_Base):
    """One processed request = one effect (a notice sent or a loan booked)."""
    __tablename__ = "processed_requests"

    idempotency_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    system: Mapped[str] = mapped_column(String(30))   # notice_service, core_banking
    kind: Mapped[str] = mapped_column(String(30))     # send_notice, book_loan
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    processed_at: Mapped[str] = mapped_column(String(40))
    repeats: Mapped[int] = mapped_column(Integer, default=0)  # same key sent again


class Faults(_Base):
    """Failure injection settings (one row)."""
    __tablename__ = "faults"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fail_next: Mapped[int] = mapped_column(Integer, default=0)
    delay_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    lose_confirmation_next: Mapped[int] = mapped_column(Integer, default=0)


_ENGINES: dict[str, Engine] = {}


def _engine() -> Engine:
    load_dotenv(PROJECT_ROOT / ".env")
    url = os.getenv("RECEIVER_DATABASE_URL") or "sqlite:///receiver.db"
    path = url.replace("sqlite:///", "")
    if not Path(path).is_absolute():
        path = str((PROJECT_ROOT / path).resolve())
    if path not in _ENGINES:
        engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False,
                                                                   "timeout": 30})

        @event.listens_for(engine, "connect")
        def _wal(dbapi_conn, _record):
            dbapi_conn.execute("PRAGMA journal_mode=WAL")

        _Base.metadata.create_all(engine)
        with Session(engine) as s:
            if s.get(Faults, 1) is None:
                s.add(Faults(id=1))
                s.commit()
        _ENGINES[path] = engine
    return _ENGINES[path]


def dispose() -> None:
    for engine in _ENGINES.values():
        engine.dispose()
    _ENGINES.clear()


def set_faults(fail_next: Optional[int] = None, delay_seconds: Optional[float] = None,
               lose_confirmation_next: Optional[int] = None) -> dict:
    with Session(_engine()) as s:
        f = s.get(Faults, 1)
        if fail_next is not None:
            f.fail_next = fail_next
        if delay_seconds is not None:
            f.delay_seconds = delay_seconds
        if lose_confirmation_next is not None:
            f.lose_confirmation_next = lose_confirmation_next
        s.commit()
        return faults()


def reset_faults() -> dict:
    return set_faults(0, 0.0, 0)


def faults() -> dict:
    with Session(_engine()) as s:
        f = s.get(Faults, 1)
        return {"fail_next": f.fail_next, "delay_seconds": f.delay_seconds,
                "lose_confirmation_next": f.lose_confirmation_next}


def _process(kind: str, key: str, payload: dict) -> dict:
    if not key:
        raise ReceiverError("an idempotency key is required")
    with Session(_engine()) as s:
        f = s.get(Faults, 1)
        delay = f.delay_seconds
        if f.fail_next > 0:
            f.fail_next -= 1
            s.commit()
            raise ReceiverError(f"simulated failure ({kind})")
        existing = s.get(Processed, key)
        if existing is not None:  # the same key again: the original result, no second effect
            existing.repeats += 1
            s.commit()
            return dict(existing.result, duplicate=True)
        prefix = "NTC" if kind == "send_notice" else "LN"
        result = {"idempotency_key": key, "system": SYSTEMS[kind], "status": "processed",
                  "reference": f"{prefix}-{uuid.uuid4().hex[:10].upper()}",
                  "processed_at": datetime.now(timezone.utc).isoformat()}
        s.add(Processed(idempotency_key=key, system=SYSTEMS[kind], kind=kind, payload=payload,
                        result=result, processed_at=result["processed_at"]))
        lose = f.lose_confirmation_next > 0
        if lose:
            f.lose_confirmation_next -= 1
        s.commit()  # the effect has happened
    if delay:
        time.sleep(delay)
    if lose:
        raise ReceiverTimeout(f"no confirmation from {SYSTEMS[kind]} (simulated lost "
                              "confirmation; the request was processed)")
    return result


def send_notice(key: str, payload: dict) -> dict:
    """Send a decision notice to the applicant (notice service)."""
    return _process("send_notice", key, payload)


def book_loan(key: str, payload: dict) -> dict:
    """Book an approved loan in the core banking system."""
    return _process("book_loan", key, payload)


def lookup(key: str) -> Optional[dict]:
    """Was this idempotency key processed? Returns the original result, or None."""
    with Session(_engine()) as s:
        row = s.get(Processed, key)
        return None if row is None else dict(row.result)


def effects() -> dict:
    """What the two systems have done, for the receiver view and the tests."""
    with Session(_engine()) as s:
        rows = s.scalars(select(Processed).order_by(Processed.processed_at)).all()
        notices = [r for r in rows if r.kind == "send_notice"]
        loans = [r for r in rows if r.kind == "book_loan"]
        return {
            "notices_sent": len(notices), "loans_booked": len(loans),
            "repeated_keys": sum(r.repeats for r in rows),
            "rows": [{"system": r.system, "kind": r.kind, "idempotency_key": r.idempotency_key,
                      "reference": r.result.get("reference"), "processed_at": r.processed_at,
                      "application_id": r.payload.get("application_id"),
                      "notice_type": r.payload.get("notice_type"),
                      "amount": r.payload.get("amount"), "repeats": r.repeats} for r in rows],
        }

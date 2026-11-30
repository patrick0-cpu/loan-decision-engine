"""Bulk intake (page 3): stage many application sets, then start them with a chosen number of
application workers.

A set is one JSON per application in the inbox format (`event_id`, `form`, `documents`: slot ->
file name) plus its documents, uploaded as a zip or as loose files. Staging validates every set
with the step 1 checks (required form fields, both documents present, PDF/PNG/JPG by signature,
at most 10 MB) and creates no application and no event: sets wait in `staged_applications` and
the staging folder until they are started or removed. Start records one `application_submitted`
event per valid set (rule 16: the page starts no process); the supervisor runs them with at most
the selected number of application workers (`max_workers` on each event). "Run again" submits the
same sets as new applications (`<event_id>-run<N>`); earlier runs stay as they are.
"""
import io
import json
import shutil
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from loan_system import events
from loan_system import settings
from loan_system.db import Application, Event, StagedApplication, utcnow
from loan_system.documents import DOC_TYPES, MAX_BYTES, DocumentError, detect_type
from loan_system.workflow import REQUIRED_FIELDS


def _files(uploads: Iterable[tuple[str, bytes]]) -> dict[str, bytes]:
    """Every uploaded file by its base name; zips are opened (nested folders flattened)."""
    out: dict[str, bytes] = {}
    for name, data in uploads:
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    if not info.is_dir() and not info.filename.startswith("__MACOSX"):
                        out[PurePosixPath(info.filename).name] = z.read(info)
        else:
            out[Path(name).name] = data
    return out


def _problems(form: dict, docs: dict, files: dict) -> list[str]:
    problems = [f"missing form field: {f}" for f in REQUIRED_FIELDS if form.get(f) in (None, "")]
    for slot in DOC_TYPES:
        fname = docs.get(slot)
        if not fname:
            problems.append(f"no {slot.replace('_', ' ')} named in the set")
        elif fname not in files:
            problems.append(f"{slot.replace('_', ' ')} file {fname} is missing")
        else:
            data = files[fname]
            if len(data) > MAX_BYTES:
                problems.append(f"{fname} is {len(data) / 1e6:.1f} MB (limit 10 MB)")
            try:
                detect_type(data)
            except DocumentError:
                problems.append(f"{fname} is not a PDF, PNG or JPG")
    return problems


def _event_taken(s: Session, event_id: str) -> bool:
    if s.scalar(select(func.count()).select_from(Event).where(Event.event_id == event_id)):
        return True
    return bool(s.scalar(select(func.count()).select_from(StagedApplication).where(
        StagedApplication.event_id == event_id, StagedApplication.status.in_(("staged", "submitted")))))


def stage(engine, uploads: Iterable[tuple[str, bytes]], batch_id: Optional[str] = None) -> str:
    """Stage every application set in the uploads into a batch. Returns the batch id."""
    batch_id = batch_id or f"batch-{utcnow():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    files = _files(uploads)
    folder = settings.staging_dir() / batch_id
    with Session(engine) as s:
        for name in sorted(files):
            if not name.lower().endswith(".json"):
                continue
            try:
                spec = json.loads(files[name].decode("utf-8"))
                event_id = str(spec["event_id"]).strip()
            except (ValueError, KeyError, UnicodeDecodeError) as exc:
                s.add(StagedApplication(batch_id=batch_id, base_event_id=name, event_id=name,
                                        full_name=None, status="invalid",
                                        problems=[f"{name} is not an application set ({exc.__class__.__name__})"]))
                continue
            form = spec.get("form") or {}
            docs = spec.get("documents") or {}
            problems = _problems(form, docs, files)
            status = "invalid" if problems else "staged"
            if _event_taken(s, event_id):
                status, problems = "duplicate", problems + [f"event_id {event_id} was already used"]
            stored = {}
            if status != "invalid":
                target = folder / event_id
                target.mkdir(parents=True, exist_ok=True)
                for slot in DOC_TYPES:
                    (target / docs[slot]).write_bytes(files[docs[slot]])
                    stored[slot] = str(target / docs[slot])
            s.add(StagedApplication(batch_id=batch_id, base_event_id=event_id, event_id=event_id,
                                    full_name=form.get("full_name"), form=form, documents=stored or docs,
                                    problems=problems, status=status))
        s.commit()
    return batch_id


def rows(engine, batch_id: str) -> list[dict]:
    """The staged queue with each application's progress (read from the database)."""
    with Session(engine) as s:
        staged = s.scalars(select(StagedApplication).where(StagedApplication.batch_id == batch_id)
                           .order_by(StagedApplication.base_event_id, StagedApplication.run_number)).all()
        out = []
        for r in staged:
            app = None
            if r.status == "submitted":
                app = s.scalars(select(Application).where(Application.source_event_id == r.event_id)).first()
            ev = s.scalars(select(Event).where(Event.event_id == r.event_id)).first() if r.status == "submitted" else None
            if app is not None:
                progress = app.status
            elif ev is not None:
                progress = "failed" if ev.status == "failed" else "waiting" if ev.status == "pending" else "processing"
            else:
                progress = r.status
            out.append({"id": r.id, "event_id": r.event_id, "run": r.run_number,
                        "name": (r.full_name or "?") + (f" (run {r.run_number})" if r.run_number > 1 else ""),
                        "pay_stub": Path(str((r.documents or {}).get("pay_stub") or "")).name,
                        "bank_statement": Path(str((r.documents or {}).get("bank_statement") or "")).name,
                        "staged_status": r.status, "problems": list(r.problems or []),
                        "application_id": app.id if app else r.application_id, "progress": progress})
        return out


def summary(table: list[dict]) -> dict:
    submitted = [r for r in table if r["staged_status"] == "submitted"]
    done = sum(r["progress"] in ("in_review", "escalated", "stopped_incomplete", "approved", "denied",
                                 "completed", "actions_pending", "awaiting_second_approval") for r in submitted)
    return {"done": done, "in_progress": sum(r["progress"] in ("processing", "submitted") for r in submitted),
            "waiting": sum(r["progress"] == "waiting" for r in submitted),
            "failed": sum(r["progress"] == "failed" for r in submitted),
            "staged": sum(r["staged_status"] == "staged" for r in table)}


def _submit(engine, row_id: int, max_workers: int, who: str) -> bool:
    """Record the set's application_submitted event, then mark the row submitted. Each write is
    its own short transaction (never one inside another: SQLite has one writer at a time)."""
    with Session(engine) as s:
        r = s.get(StagedApplication, row_id)
        if r is None or r.status != "staged":
            return False
        event_id, payload = r.event_id, {"form": r.form, "documents": r.documents,
                                          "max_workers": max_workers, "staged_id": r.id,
                                          "batch_id": r.batch_id, "submitted_by": who}
        taken = _event_taken_other(s, event_id)
        if taken:
            r.status = "duplicate"
            r.problems = list(r.problems or []) + [f"event_id {event_id} was already used"]
            s.commit()
            return False
    events.record(engine, event_id, "application_submitted", "bulk_intake", payload,
                  actor=f"human:{who}" if who else "dashboard")
    with Session(engine) as s:
        r = s.get(StagedApplication, row_id)
        r.status, r.max_workers, r.submitted_at = "submitted", max_workers, utcnow()
        s.commit()
    return True


def _event_taken_other(s: Session, event_id: str) -> bool:
    return bool(s.scalar(select(func.count()).select_from(Event).where(Event.event_id == event_id)))


def start(engine, batch_id: str, max_workers: int, who: str = "") -> int:
    """Record one application_submitted event per staged (valid) set. Returns how many.
    Refused while the emergency stop is on."""
    from loan_system import emergency
    with Session(engine) as s:
        if emergency.active(s):
            raise RuntimeError("the emergency stop is on: no new application can be started")
    with Session(engine) as s:
        ids = [r.id for r in s.scalars(select(StagedApplication).where(
            StagedApplication.batch_id == batch_id, StagedApplication.status == "staged")
            .order_by(StagedApplication.id)).all()]
    return sum(_submit(engine, i, max_workers, who) for i in ids)


def run_again(engine, batch_id: str, max_workers: int, who: str = "",
              row_ids: Optional[list[int]] = None) -> int:
    """Submit the same sets again as new applications: event id <event_id>-run<N>."""
    from loan_system import emergency
    with Session(engine) as s:
        if emergency.active(s):
            raise RuntimeError("the emergency stop is on: no new application can be started")
    new_ids = []
    with Session(engine) as s:
        all_runs = s.scalars(select(StagedApplication).where(StagedApplication.batch_id == batch_id)).all()
        latest: dict[str, StagedApplication] = {}
        for r in all_runs:
            if r.status != "submitted" or (row_ids and r.id not in row_ids):
                continue
            if r.base_event_id not in latest or r.run_number > latest[r.base_event_id].run_number:
                latest[r.base_event_id] = r
        for base, r in sorted(latest.items()):
            number = max(x.run_number for x in all_runs if x.base_event_id == base) + 1
            again = StagedApplication(batch_id=batch_id, base_event_id=base, run_number=number,
                                      event_id=f"{base}-run{number}", full_name=r.full_name, form=r.form,
                                      documents=r.documents, problems=[], status="staged")
            s.add(again)
            s.flush()
            new_ids.append(again.id)
        s.commit()
    return sum(_submit(engine, i, max_workers, who) for i in new_ids)


def remove(engine, row_id: int) -> None:
    """Remove one staged (not started) set, with its staged files."""
    with Session(engine) as s:
        r = s.get(StagedApplication, row_id)
        if r is None or r.status == "submitted":
            return
        folder = settings.staging_dir() / r.batch_id / r.event_id
        s.delete(r)
        s.commit()
    shutil.rmtree(folder, ignore_errors=True)


def remove_staged(engine, batch_id: str) -> int:
    """Remove every set of the batch that wasn't started."""
    with Session(engine) as s:
        ids = [r.id for r in s.scalars(select(StagedApplication).where(
            StagedApplication.batch_id == batch_id, StagedApplication.status != "submitted")).all()]
    for i in ids:
        remove(engine, i)
    return len(ids)


def clear_batch(engine, batch_id: str) -> int:
    """Delete the batch's staged rows and files. Applications are never deleted."""
    with Session(engine) as s:
        staged = s.scalars(select(StagedApplication).where(StagedApplication.batch_id == batch_id)).all()
        n = len(staged)
        for r in staged:
            s.delete(r)
        s.commit()
    shutil.rmtree(settings.staging_dir() / batch_id, ignore_errors=True)
    return n


def batches(engine) -> list[str]:
    with Session(engine) as s:
        return [b for (b,) in s.execute(select(StagedApplication.batch_id).group_by(StagedApplication.batch_id)
                                        .order_by(func.max(StagedApplication.id).desc())).all()]


def link_application(engine, staged_id: Optional[int], application_id: int) -> None:
    """Called by the worker once the application exists, so the queue shows its id."""
    if not staged_id:
        return
    with Session(engine) as s:
        r = s.get(StagedApplication, staged_id)
        if r is not None and r.application_id is None:
            r.application_id = application_id
            s.commit()

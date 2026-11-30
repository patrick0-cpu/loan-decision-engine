"""The emergency stop.

Pressing "Emergency stop" (the Operations page or the navigation, for admin and senior_officer)
or `python workers.py emergency-stop` records a control event; the supervisor or the worker,
whichever claims it first (every second, or every worker cycle), applies it: the control
`emergency_stop` is set. While it is set no outbox action is sent (new sends and retries wait),
the supervisor starts no new application worker and lets running ones exit after their current
application, the page 3 form and the bulk intake's Start are disabled, and every page shows a red
banner with who stopped it and when. Nothing is lost: waiting events and outbox actions stay
pending. "Resume" (admin only, with a typed reason) clears it. Both are audit_log rows.
"""
from typing import Optional

from sqlalchemy.orm import Session

from loan_system import events
from loan_system.db import Control, log, utcnow

KEY = "emergency_stop"
TYPES = ("emergency_stop", "emergency_resume")


def state(s: Session) -> Optional[dict]:
    """The active stop ({by, role, at, source}), or None."""
    row = s.get(Control, KEY)
    v = row.value if row else None
    return v if isinstance(v, dict) and v.get("active") else None


def active(s: Session) -> bool:
    return state(s) is not None


def record_stop(engine, username: str, role: str, source: str = "dashboard") -> None:
    events.record(engine, events.new_event_id("estop"), "emergency_stop", source,
                  {"user": username, "role": role}, actor=f"human:{username}" if source == "dashboard" else source)


def record_resume(engine, username: str, reason: str) -> None:
    events.record(engine, events.new_event_id("eresume"), "emergency_resume", "dashboard",
                  {"user": username, "reason": reason}, actor=f"human:{username}")


def apply(s: Session, ev) -> str:
    """Apply a stop or resume event. The user's role is read again from the users table."""
    from loan_system import auth
    p = ev.payload or {}
    who = p.get("user") or ev.source
    if ev.source == "cli":
        role = "cli"   # whoever has a terminal on the system's computer
    else:
        u = auth.get(s, who)
        role = u.role if u is not None and u.active else None
    need = "emergency_stop" if ev.type == "emergency_stop" else "resume"
    if role != "cli" and not auth.can(role, need):
        log(s, "emergency", "code", f"{ev.type} refused", None, user=who, role=role,
            reason=f"the role {role!r} can't {need.replace('_', ' ')}")
        return f"refused: {who} ({role}) can't {need.replace('_', ' ')}"
    row = s.get(Control, KEY)
    if row is None:
        row = Control(key=KEY)
        s.add(row)
    now = utcnow()
    if ev.type == "emergency_stop":
        row.value = {"active": True, "by": who, "role": role, "at": f"{now:%Y-%m-%d %H:%M:%S}",
                     "source": ev.source}
        log(s, "emergency", f"human:{who}" if role != "cli" else "cli", "emergency stop", None,
            user=who, role=role, source=ev.source)
        what = "emergency stop applied"
    else:
        reason = (p.get("reason") or "").strip()
        if not reason:
            log(s, "emergency", "code", "emergency_resume refused", None, user=who, reason="no reason given")
            return "refused: a reason is required to resume"
        prev = dict(row.value or {})
        row.value = {"active": False, "resumed_by": who, "at": f"{now:%Y-%m-%d %H:%M:%S}", "reason": reason,
                     "stopped_by": prev.get("by"), "stopped_at": prev.get("at")}
        log(s, "emergency", f"human:{who}", "emergency stop resumed", None, user=who, reason=reason)
        what = "resumed"
    row.updated_at, row.updated_by = now, who
    return what

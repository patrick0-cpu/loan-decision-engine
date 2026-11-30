"""Sign-in and the role table (rules 28 and 29).

Passwords are stored only as salted scrypt hashes (hashlib.scrypt, n=2**14, r=8, p=1, 64 bytes,
a random 16-byte salt per user); never in code, logs, audit_log or traces. Every sign-in, failed
sign-in and user change has an audit_log row, without the password.

Roles and what each can do (CAN): `admin` everything a senior officer can, plus the worker
controls, the emergency stop's resume and the users list; `senior_officer` review, approve and
deny any case, the senior approval above SECOND_APPROVAL_ABOVE, the emergency stop and the
Operations interventions; `loan_officer` review, approve and deny, submit applications, but not
the senior approval; `viewer` read every page, no decision, approval or control.

The administrator is created at startup from ADMIN_USERNAME and ADMIN_PASSWORD (.env) if it
doesn't exist. Test users (officer.test, senior.test, viewer.test) are created only in database
copies, by the tests, from TEST_USER_PASSWORDS (.env).
"""
import hashlib
import hmac
import os
import secrets
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_system import settings
from loan_system.db import User, log, utcnow

ROLES = ("admin", "senior_officer", "loan_officer", "viewer")
ROLE_LABELS = {"admin": "Administrator", "senior_officer": "Senior officer",
               "loan_officer": "Loan officer", "viewer": "Viewer"}
CAN = {
    "review": ("admin", "senior_officer", "loan_officer"),          # decide, approve, deny
    "submit": ("admin", "senior_officer", "loan_officer"),          # page 3 form, bulk intake
    "senior_approve": ("admin", "senior_officer"),                  # above the limit, escalated cases
    "interventions": ("admin", "senior_officer"),                   # cancel, pause sending, retry
    "emergency_stop": ("admin", "senior_officer"),
    "resume": ("admin",),                                           # undo the emergency stop
    "worker_controls": ("admin",),
    "users": ("admin",),
    "chat": ROLES,
}
APPROVER_ROLES = CAN["review"]           # who may approve an external action at all
SENIOR_ROLES = CAN["senior_approve"]     # who counts as the senior approval


def can(role: Optional[str], action: str) -> bool:
    return role in CAN.get(action, ())


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=64,
                          maxmem=64 * 1024 * 1024).hex()


def hash_password(password: str) -> tuple[str, str]:
    salt = secrets.token_bytes(16)
    return _hash(password, salt), salt.hex()


def get(s: Session, username: str) -> Optional[User]:
    return s.get(User, (username or "").strip().lower())


def create_user(s: Session, username: str, display_name: str, role: str, password: str,
                by: str = "code") -> User:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    username = username.strip().lower()
    if not username or get(s, username) is not None:
        raise ValueError("the user name is empty or already used")
    if len(password) < 8:
        raise ValueError("the password needs at least 8 characters")
    h, salt = hash_password(password)
    u = User(username=username, display_name=display_name.strip() or username, role=role,
             password_hash=h, salt=salt, active=True)
    s.add(u)
    log(s, "users", by, "user created", None, username=username, role=role)
    return u


def set_active(s: Session, username: str, active: bool, by: str) -> None:
    u = get(s, username)
    if u is None:
        raise ValueError("no such user")
    u.active = active
    log(s, "users", by, "user reactivated" if active else "user deactivated", None, username=u.username)


def reset_password(s: Session, username: str, password: str, by: str) -> None:
    u = get(s, username)
    if u is None:
        raise ValueError("no such user")
    if len(password) < 8:
        raise ValueError("the password needs at least 8 characters")
    u.password_hash, u.salt = hash_password(password)
    log(s, "users", by, "password reset", None, username=u.username)


def sign_in(s: Session, username: str, password: str) -> Optional[User]:
    """The active user whose password matches, or None. Both outcomes are logged (no password);
    the caller shows the same message whatever was wrong."""
    u = get(s, username)
    ok = (u is not None and u.active and hmac.compare_digest(_hash(password, bytes.fromhex(u.salt)),
                                                             u.password_hash))
    if ok:
        u.last_sign_in = utcnow()
        log(s, "users", f"human:{u.username}", "signed in", None, username=u.username, role=u.role)
    else:
        log(s, "users", "code", "sign-in failed", None, username=(username or "")[:60],
            reason="unknown or inactive user" if u is None or not u.active else "wrong password")
    s.commit()
    return u if ok else None


def ensure_admin(engine) -> Optional[str]:
    """Create the administrator from ADMIN_USERNAME and ADMIN_PASSWORD if it doesn't exist.
    Returns what happened, or None when nothing was needed."""
    name = (settings.get("ADMIN_USERNAME") or "").strip().lower()
    password = settings.get("ADMIN_PASSWORD") or ""
    if not name or not password:
        return "ADMIN_USERNAME or ADMIN_PASSWORD is not set in .env; no administrator created"
    with Session(engine) as s:
        if get(s, name) is not None:
            return None
        create_user(s, name, "Administrator", "admin", password, by="code")
        s.commit()
    return f"administrator {name} created"


def test_passwords() -> dict[str, str]:
    """TEST_USER_PASSWORDS from .env: user:password pairs separated by commas."""
    out = {}
    for item in (os.getenv("TEST_USER_PASSWORDS") or settings.get("TEST_USER_PASSWORDS") or "").split(","):
        if ":" in item:
            u, p = item.split(":", 1)
            out[u.strip()] = p.strip()
    return out


TEST_USERS = {"officer.test": ("Test Loan Officer", "loan_officer"),
              "senior.test": ("Test Senior Officer", "senior_officer"),
              "viewer.test": ("Test Viewer", "viewer")}


def ensure_test_users(engine) -> list[str]:
    """Create the three test users in a database copy (the tests call this; never the real
    database)."""
    pw = test_passwords()
    made = []
    with Session(engine) as s:
        for name, (display, role) in TEST_USERS.items():
            if get(s, name) is None and pw.get(name):
                create_user(s, name, display, role, pw[name], by="test setup")
                made.append(name)
        s.commit()
    return made


def users(s: Session) -> list[User]:
    return list(s.scalars(select(User).order_by(User.username)).all())

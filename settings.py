"""Configurable settings from .env, with the defaults from the design.

Durations: NAME_HOURS is the setting; NAME_MINUTES or NAME_SECONDS override it (for tests, so a
timeout can be tested without waiting hours).
"""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULTS = {
    "APPROVAL_EXPIRY_HOURS": "72",
    "REVIEW_DEADLINE_HOURS": "48",
    "SECOND_APPROVAL_ABOVE": "25000",
    "RECEIVER_MAX_ATTEMPTS": "3",
    "RECEIVER_RETRY_DELAY_SECONDS": "2",   # first retry delay; doubles each attempt
    "EXTRACTION_MODE": "hybrid",
    "DECISION_MODE": "kev",
    "SHADOW_MODE": "false",                # false, true, or sample (every SHADOW_SAMPLE_EVERY-th case)
    "SHADOW_SAMPLE_EVERY": "10",
    "KEV_BASE_URL": "http://localhost:8000",
    "KEV_TIMEOUT_SECONDS": "60",
    "KEV_ATTENTION_THRESHOLD": "0.7",
    "DUE_SOON_HOURS": "4",
    "WAITING_WARN_SHARE": "0.75",
    "WORKER_POLL_SECONDS": "2",
    "EVENT_CLAIM_TIMEOUT_MINUTES": "15",   # an event stuck in processing is reclaimed after this
    "PHOENIX_ENABLED": "false",
}


def get(name: str) -> str:
    return os.getenv(name) or DEFAULTS.get(name, "")


def number(name: str) -> float:
    return float(get(name))


def flag(name: str) -> bool:
    return get(name).strip().lower() in ("1", "true", "yes", "on")


def shadow_runs(application_id: int) -> bool:
    """Whether the shadow decision mode runs for this application. SHADOW_MODE=true: every
    application; sample: every SHADOW_SAMPLE_EVERY-th application, chosen by application id
    (id divisible by N), so the choice is reproducible; false (or anything else): never."""
    mode = get("SHADOW_MODE").strip().lower()
    if mode in ("1", "true", "yes", "on"):
        return True
    if mode == "sample":
        every = max(1, int(number("SHADOW_SAMPLE_EVERY")))
        return application_id % every == 0
    return False


def duration(base: str) -> timedelta:
    """`base` without the unit, e.g. "REVIEW_DEADLINE": the most specific unit given wins."""
    for unit, factor in (("SECONDS", 1), ("MINUTES", 60), ("HOURS", 3600)):
        value = os.getenv(f"{base}_{unit}")
        if value:
            return timedelta(seconds=float(value) * factor)
    for unit, factor in (("HOURS", 3600), ("MINUTES", 60), ("SECONDS", 1)):
        value = DEFAULTS.get(f"{base}_{unit}")
        if value:
            return timedelta(seconds=float(value) * factor)
    raise KeyError(base)


def inbox_dir() -> Path:
    """Where new-application files are dropped (INBOX_DIR; tests point it at a scratch folder)."""
    path = Path(os.getenv("INBOX_DIR") or PROJECT_ROOT / "inbox")
    return path if path.is_absolute() else PROJECT_ROOT / path

"""Worker controls from a second terminal, while `python run.py` runs.

    python workers.py status      the permanent worker, each application worker, the limit
    python workers.py limit N     at most N application workers (or: limit auto)
    python workers.py pause       start no new application worker
    python workers.py resume
    python workers.py emergency-stop   stop sending any external action and starting applications

Each command records a control event, as the Operations page does (rule 16); the supervisor
applies it within a second. Lowering the limit or pausing never stops a worker mid-application:
running workers finish their application first.
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def record(kind: str, payload: dict) -> None:
    from loan_system import events
    from loan_system.db import get_engine
    ev, _ = events.record(get_engine(), events.new_event_id("workers"), kind, "cli",
                          {**payload, "by": "cli"}, actor="cli")
    print(f"recorded {kind} {payload or ''} (event {ev.event_id}); the supervisor applies it")


def status() -> None:
    from sqlalchemy.orm import Session
    from loan_system.db import Control, get_engine
    with Session(get_engine()) as s:
        row = s.get(Control, "supervisor_state")
        state = row.value if row else None
    if not state or state.get("stopped") or time.time() - state.get("heartbeat", 0) > 10:
        print("supervisor not running (start it with: python run.py)")
        return
    plan = state.get("plan") or {}
    res = plan.get("resources") or {}
    print(f"supervisor pid {state['pid']}; starting new application workers "
          f"{'PAUSED' if state.get('paused') else 'allowed'}")
    print(f"limit {plan.get('limit')} ({plan.get('limit_reason')}); suggested {plan.get('suggested')}: "
          f"{plan.get('suggested_reason')}")
    print(f"resources: {res.get('cores')} cores, {res.get('memory_available_gb')} of "
          f"{res.get('memory_total_gb')} GB memory free, GPU {res.get('gpu') or 'none'}")
    for w in state.get("workers") or []:
        what = f"application #{w['application_id']} (event {w['event_id']})" if w.get("event_id") else "idle"
        print(f"  {w['id']:12} pid {w['pid']:<7} {w['role']:5} since {w['started']}  {what}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["status", "limit", "pause", "resume", "emergency-stop"])
    p.add_argument("value", nargs="?", help="for limit: a whole number, or auto")
    args = p.parse_args()
    if args.command == "status":
        status()
    elif args.command == "limit":
        if args.value is None or (args.value != "auto" and not args.value.isdigit()) or args.value == "0":
            p.error("limit needs a whole number of at least 1, or auto")
        record("workers_limit", {"limit": "auto" if args.value == "auto" else int(args.value)})
    elif args.command == "emergency-stop":
        from loan_system import emergency
        from loan_system.db import get_engine
        emergency.record_stop(get_engine(), "cli", "cli", source="cli")
        print("recorded the emergency stop; the supervisor or the worker applies it at once. "
              "Resume is on the Operations page (administrator, with a reason).")
    elif args.command == "pause":
        record("workers_pause", {})
    else:
        record("workers_resume", {})


if __name__ == "__main__":
    main()

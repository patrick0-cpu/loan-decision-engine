"""The computer's resources, the application-worker limit, and the suggested number of workers.

Limit (WORKERS_LIMIT=auto), from what is measured at startup:

    cpu_term = cores - 2                       (2 cores stay free for Streamlit, the supervisor
                                                and the local model servers' own threads)
               (cores - 2) // 2 with no GPU    (without a GPU, Kev and d1 compute on the CPU too)
    mem_term = (available memory - 1 GB) // memory per worker
                                               (1 GB stays free for Streamlit, about 0.1 GB measured,
                                                and the system;
                                                memory per worker is the peak measured on a
                                                running application worker, 0.5 GB until then)
    limit    = max(1, min(cpu_term, mem_term))

The GPU is read with nvidia-smi (name, total and free memory). It enters the limit only through
the CPU term: application workers don't use the GPU themselves, they queue requests to the Kev
and d1 servers, which hold their models in GPU memory. A whole number in WORKERS_LIMIT replaces
the formula.

Suggested number (always below the limit, 1 when the limit is 1):

    suggested = max(1, min(limit - 1, floor(kev_slots / kev_share)))

kev_slots is how many requests Kev serves at once (`total_slots` from /props, else the length
of /slots, else 1); kev_share is the median share of an application's worker time spent waiting
for Kev (from audit_log; before any run, from the newest cost_model.json with per-application
rows). With s slots each application spends a share k of its time on Kev, so about s / k workers
keep Kev's slots busy; past that number extra workers mostly wait for Kev.
"""
import json
import math
import os
import shutil
import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKER_GB = 0.5
RESERVE_GB = 1.0
FREE_CORES = 2


@dataclass
class Resources:
    cores: int
    memory_total_gb: float
    memory_available_gb: float
    gpu: Optional[str] = None
    gpu_memory_total_mb: Optional[int] = None
    gpu_memory_free_mb: Optional[int] = None
    worker_gb: float = DEFAULT_WORKER_GB
    worker_gb_measured: bool = False


def gpu_info() -> tuple[Optional[str], Optional[int], Optional[int]]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, None, None
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.free",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, total, free = [x.strip() for x in out.stdout.strip().splitlines()[0].split(",")]
        return name, int(float(total)), int(float(free))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None, None, None


def process_gb(pid: int) -> Optional[float]:
    try:
        import psutil
        return psutil.Process(pid).memory_info().rss / 2**30
    except Exception:  # noqa: BLE001 - not measurable: the default applies
        return None


def measure(worker_pid: Optional[int] = None) -> Resources:
    import psutil
    vm = psutil.virtual_memory()
    name, total, free = gpu_info()
    r = Resources(cores=os.cpu_count() or 1, memory_total_gb=round(vm.total / 2**30, 2),
                  memory_available_gb=round(vm.available / 2**30, 2), gpu=name,
                  gpu_memory_total_mb=total, gpu_memory_free_mb=free)
    if worker_pid:
        gb = process_gb(worker_pid)
        if gb:
            r.worker_gb, r.worker_gb_measured = round(max(gb, 0.05), 3), True
    return r


def auto_limit(r: Resources) -> dict:
    cpu = r.cores - FREE_CORES
    if not r.gpu:
        cpu //= 2
    mem = math.floor((r.memory_available_gb - RESERVE_GB) / r.worker_gb)
    return {"cpu_term": max(cpu, 0), "mem_term": max(mem, 0), "limit": max(1, min(cpu, mem))}


def configured_limit(r: Resources) -> tuple[int, str]:
    """WORKERS_LIMIT: `auto` (the formula) or a whole number."""
    value = (os.getenv("WORKERS_LIMIT") or "auto").strip().lower()
    if value != "auto":
        try:
            n = int(value)
            if n >= 1:
                return n, f"WORKERS_LIMIT={n}"
        except ValueError:
            pass
    a = auto_limit(r)
    return a["limit"], (f"auto: min(cpu {a['cpu_term']}, memory {a['mem_term']})")


def kev_slots(base_url: str) -> tuple[int, str]:
    import requests
    base = base_url.rstrip("/")
    try:
        r = requests.get(f"{base}/props", timeout=3)
        if r.ok and isinstance(r.json().get("total_slots"), int):
            return r.json()["total_slots"], "/props total_slots"
    except Exception:  # noqa: BLE001
        pass
    try:
        r = requests.get(f"{base}/slots", timeout=3)
        if r.ok and isinstance(r.json(), list) and r.json():
            return len(r.json()), "/slots"
    except Exception:  # noqa: BLE001
        pass
    return 1, "not reported (1 assumed)"


def kev_share_from_audit(engine, last: int = 50) -> tuple[Optional[float], int]:
    """Median over the last applications: Kev request seconds / the worker's time on the
    application (first audit row to the last of step 9 and queue priority)."""
    from sqlalchemy import text
    with engine.connect() as c:
        rows = c.execute(text(
            "SELECT application_id, step, actor, action, details, created_at FROM audit_log "
            "WHERE application_id IN (SELECT DISTINCT application_id FROM audit_log "
            "  WHERE step = 'gatekeeper' ORDER BY application_id DESC LIMIT :n) "
            "ORDER BY id"), {"n": last}).all()
    apps: dict[int, dict] = {}
    for app_id, step, actor, action, details, created in rows:
        a = apps.setdefault(app_id, {"start": None, "end": None, "kev": 0.0})
        t = created if isinstance(created, datetime) else datetime.fromisoformat(str(created))
        if a["start"] is None:
            a["start"] = t
        if step in ("gatekeeper", "queue_priority"):
            a["end"] = t
        if actor == "kev" and action == "kev request":
            d = json.loads(details) if isinstance(details, str) else (details or {})
            a["kev"] += float(d.get("duration_seconds") or 0)
    shares = [a["kev"] / s for a in apps.values() if a["end"] and a["start"]
              and (s := (a["end"] - a["start"]).total_seconds()) > 0 and a["kev"] > 0]
    return (statistics.median(shares) if shares else None), len(shares)


def kev_share_from_cost_model() -> tuple[Optional[float], str]:
    """The newest eval/results/*/cost_model.json with per-application rows (runs without the
    removed shadow mode)."""
    for f in sorted((ROOT / "eval" / "results").glob("*/cost_model.json"), reverse=True):
        try:
            rows = json.loads(f.read_text(encoding="utf-8")).get("per_application_rows") or []
        except (OSError, ValueError):
            continue
        shares = [r["kev_seconds"] / r["worker_seconds"] for r in rows
                  if r.get("worker_seconds") and r.get("kev_seconds")]
        if shares:
            return statistics.median(shares), f.relative_to(ROOT).as_posix()
    return None, ""


def suggest(limit: int, slots: int, share: Optional[float]) -> int:
    if limit <= 1 or not share:
        return 1
    return max(1, min(limit - 1, math.floor(slots / share)))


def _fraction(share: float) -> str:
    for value, words in ((0.125, "an eighth"), (0.2, "a fifth"), (0.25, "a quarter"),
                         (1 / 3, "a third"), (0.5, "half"), (2 / 3, "two thirds"),
                         (0.75, "three quarters")):
        if abs(share - value) <= 0.04:
            return f"about {words}"
    return f"about {share:.0%}"


def plan(engine=None, kev_url: Optional[str] = None, worker_pid: Optional[int] = None,
         limit_override: Optional[int] = None) -> dict:
    """Everything the supervisor and the Operations page show: resources, limit, suggested."""
    r = measure(worker_pid)
    limit, limit_reason = configured_limit(r)
    if limit_override:
        limit, limit_reason = limit_override, "set from the dashboard or the CLI"
    slots, slots_src = kev_slots(kev_url or os.getenv("KEV_BASE_URL") or "http://localhost:8000")
    share, n_runs, share_src = None, 0, ""
    if engine is not None:
        share, n_runs = kev_share_from_audit(engine)
        share_src = f"audit_log, median of {n_runs} application(s)" if share else ""
    if share is None:
        share, share_src = kev_share_from_cost_model()
    n = suggest(limit, slots, share)
    if share:
        reason = (f"{n} worker{'s' if n != 1 else ''}: Kev answers {slots} request"
                  f"{'s' if slots != 1 else ''} at a time and takes {_fraction(share)} of each "
                  f"application's time")
        if n == limit - 1 and math.floor(slots / share) > n:
            reason += f" (capped at the limit {limit} minus 1)"
    else:
        reason = "1 worker: no measured Kev share yet"
    if limit <= 1:
        reason = "1 worker: the limit is 1"
    return {"resources": asdict(r), "auto": auto_limit(r), "limit": limit,
            "limit_reason": limit_reason, "kev_slots": slots, "kev_slots_source": slots_src,
            "kev_share": round(share, 4) if share else None, "kev_share_source": share_src,
            "suggested": n, "suggested_reason": reason}

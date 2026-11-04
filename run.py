"""Start, stop and check the system's processes.

    python run.py start                      dashboard + worker (+ Phoenix if PHOENIX_ENABLED=true)
    python run.py start dashboard phoenix    only these
    python run.py start --trace              also Phoenix, and dashboard and worker send traces to it
    python run.py stop                       everything this script started
    python run.py stop worker
    python run.py restart [names]
    python run.py status

Components: `dashboard` (Streamlit, http://localhost:8501), `worker` (python worker.py) and
`phoenix` (local trace viewer, http://localhost:6006). Kev 4B runs as its own llama.cpp server
and is not started here; `status` shows whether it answers at KEV_BASE_URL.

Processes run in the background and keep running after this script exits. Their process ids
are kept in .run/pids.json and their output in .run/logs/<name>.log (both git-ignored). Use the
project's virtual environment: .venv\\Scripts\\python run.py ... (Windows) or
.venv/bin/python run.py ... (macOS, Linux).
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN = ROOT / ".run"
PIDS = RUN / "pids.json"
LOGS = RUN / "logs"
WINDOWS = os.name == "nt"
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT") or 8501)
PHOENIX_PORT = 6006


def _env_file() -> dict:
    try:
        from dotenv import dotenv_values
        return {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    except ImportError:
        return {}


def components(trace: bool) -> dict:
    """name -> (command, url to check or None, extra environment)."""
    py = sys.executable
    traced = {"PHOENIX_ENABLED": "true"} if trace else {}
    return {
        "phoenix": ([py, "-m", "phoenix.server.main", "serve"],
                    f"http://localhost:{PHOENIX_PORT}/",
                    {"PHOENIX_WORKING_DIR": str(ROOT / "phoenix_data"), "PHOENIX_PORT": str(PHOENIX_PORT)}),
        "worker": ([py, "-W", "ignore", str(ROOT / "worker.py")], None, traced),
        "dashboard": ([py, "-m", "streamlit", "run", str(ROOT / "app" / "Home.py"),
                       "--server.headless", "true", "--server.port", str(DASHBOARD_PORT)],
                      f"http://localhost:{DASHBOARD_PORT}/_stcore/health", traced),
    }


ORDER = ["phoenix", "worker", "dashboard"]  # start order; stop runs in reverse


# ------------------------------------------------------------------ process helpers

def _load() -> dict:
    try:
        return json.loads(PIDS.read_text())
    except (OSError, ValueError):
        return {}


def _save(pids: dict) -> None:
    RUN.mkdir(exist_ok=True)
    PIDS.write_text(json.dumps(pids, indent=1))


def alive(pid: int) -> bool:
    if not pid:
        return False
    if WINDOWS:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def answers(url: str, timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status < 500
    except Exception:  # noqa: BLE001 - any failure means "not answering"
        return False


def kill(pid: int) -> None:
    """Stop a process and its children."""
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        import signal
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass


# ------------------------------------------------------------------ commands

def start(names: list[str], trace: bool) -> None:
    comps = components(trace)
    pids = _load()
    LOGS.mkdir(parents=True, exist_ok=True)
    for name in [n for n in ORDER if n in names]:
        cmd, url, extra = comps[name]
        if alive(pids.get(name, {}).get("pid", 0)):
            print(f"{name:9} already running (pid {pids[name]['pid']})")
            continue
        if url and answers(url):
            print(f"{name:9} something already answers at {url}; not starting another one")
            continue
        # .env first, then the shell's variables (they win, as with load_dotenv), then this
        # component's own settings.
        env = {**_env_file(), **os.environ, **extra, "PYTHONIOENCODING": "utf-8"}
        log = open(LOGS / f"{name}.log", "a", encoding="utf-8")
        log.write(f"\n--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        log.flush()
        kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS} \
            if WINDOWS else {"start_new_session": True}
        p = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, **kwargs)
        pids[name] = {"pid": p.pid, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "url": url, "trace": bool(extra.get("PHOENIX_ENABLED"))}
        _save(pids)
        ready = _wait(name, p.pid, url)
        where = f" at {url.replace('/_stcore/health', '')}" if url else ""
        print(f"{name:9} {'started' if ready else 'NOT READY (see .run/logs/' + name + '.log)'}"
              f"{where} (pid {p.pid})")


def _wait(name: str, pid: int, url, timeout: float = 90) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not alive(pid):
            return False
        if url is None:
            if time.time() - t0 > 3:  # the worker has no port: running for 3 s counts as started
                return True
        elif answers(url):
            return True
        time.sleep(0.5)
    return False


def stop(names: list[str]) -> None:
    pids = _load()
    for name in [n for n in reversed(ORDER) if n in names]:
        pid = pids.get(name, {}).get("pid", 0)
        if not alive(pid):
            print(f"{name:9} not running")
        else:
            kill(pid)
            for _ in range(20):
                if not alive(pid):
                    break
                time.sleep(0.25)
            print(f"{name:9} {'stopped' if not alive(pid) else 'STILL RUNNING'} (pid {pid})")
        pids.pop(name, None)
    _save(pids)


def status() -> None:
    pids = _load()
    for name in ORDER:
        info = pids.get(name, {})
        pid = info.get("pid", 0)
        url = info.get("url") or components(False)[name][1]
        if alive(pid):
            state = f"running (pid {pid}, since {info.get('started')})"
            if url:
                state += ", " + ("answers at " + url.replace("/_stcore/health", "") if answers(url)
                                 else "not answering yet")
            if info.get("trace"):
                state += ", sending traces"
        elif url and answers(url):
            state = f"answers at {url.replace('/_stcore/health', '')} (not started by run.py)"
        else:
            state = "stopped"
        print(f"{name:9} {state}")
    kev = (_env_file().get("KEV_BASE_URL") or os.getenv("KEV_BASE_URL") or "http://localhost:8000").rstrip("/")
    print(f"{'kev':9} {'answers at ' + kev if answers(kev + '/health') else 'not answering at ' + kev}"
          " (started separately: llama.cpp server)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["start", "stop", "restart", "status"])
    p.add_argument("names", nargs="*", choices=ORDER, metavar="component",
                   help="dashboard, worker, phoenix (default: all)")
    p.add_argument("--trace", action="store_true",
                   help="start Phoenix too and make the dashboard and worker send traces to it")
    args = p.parse_args()
    enabled = os.getenv("PHOENIX_ENABLED") or _env_file().get("PHOENIX_ENABLED") or "false"
    trace = args.trace or enabled.strip().lower() == "true"
    names = args.names or (ORDER if trace or args.command != "start" else ["worker", "dashboard"])
    if args.trace and "phoenix" not in names and args.command in ("start", "restart"):
        names = ["phoenix"] + names
    if args.command == "status":
        status()
    elif args.command == "stop":
        stop(names)
    elif args.command == "start":
        start(names, trace)
    else:
        stop(names)
        start(names, trace)


if __name__ == "__main__":
    main()

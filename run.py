"""The supervisor: starts and watches every process of the system, in one terminal.

    python run.py              start everything, show every process's log here; Ctrl+C stops all
    python run.py --no-browser the same, without opening the dashboard in the browser
    python run.py status       what is running (from another terminal)

Start order, each step waiting for the one before and ending with [success] or [failure]:
1. Kev 4B: reused if KEV_BASE_URL already answers (and then left running on exit); otherwise
   KEV_COMMAND is started and its /health is awaited.
2. d1 2B: the same with D1_BASE_URL and D1_COMMAND.
3. The school server: /api/tags answers; if the active model isn't loaded (/api/ps), it is
   warmed in the background with one minimal request (llm.warm_up), and the time is logged.
4. The permanent worker (worker-main). Application workers start on demand: one per
   application waiting, never more than the limit (resources.py), and each exits when no
   application is left.
5. Streamlit, then the dashboard opens in the default browser once it answers.
6. The MLflow UI when MLFLOW_ENABLED=true.

Every line in this terminal starts with its source and the time: [run], [kev], [d1],
[worker-main], [worker-1], [streamlit], [mlflow]. Only a Streamlit failure stops the startup;
anything else keeps running as described in the summary. Child processes start without console
windows on Windows. The terminal takes no commands: worker controls come from the dashboard
(Operations page) or `python workers.py` in a second terminal, as events the supervisor applies.

Ctrl+C: application workers finish or release their current event (they stop between events;
one still busy after WORKER_STOP_GRACE_SECONDS is stopped and its event goes back to pending),
then every process run.py started is stopped and its port is checked free. Processes run.py
didn't start (a Kev that was already running) keep running.
"""
import argparse
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
RUN = ROOT / ".run"
WINDOWS = os.name == "nt"
NO_WINDOW = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if WINDOWS else 0
_print_lock = threading.Lock()


def env_file() -> dict:
    try:
        from dotenv import dotenv_values
        return {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    except ImportError:
        return {}


def setting(name: str, default: str = "") -> str:
    return os.getenv(name) or env_file().get(name) or default


def log(source: str, text: str) -> None:
    with _print_lock:
        print(f"[{source} {time.strftime('%H:%M:%S')}] {text}", flush=True)


def answers(url: str, timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status < 500
    except Exception:  # noqa: BLE001 - any failure means "not answering"
        return False


def port_of(url: str) -> Optional[int]:
    u = urlparse(url)
    return u.port or (443 if u.scheme == "https" else 80)


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def kill_tree(pid: int) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass


class Child:
    """A process run.py started: its output goes to this terminal with a prefix."""

    def __init__(self, name: str, cmd: list[str], env: dict, port: Optional[int] = None,
                 role: str = "service", watch_for: Optional[str] = None):
        self.name, self.cmd, self.port, self.role = name, cmd, port, role
        self.started_at = time.time()
        self.last_lines: list[str] = []
        self.seen = threading.Event()
        self.watch_for = watch_for
        kwargs = {"creationflags": NO_WINDOW} if WINDOWS else {"start_new_session": True}
        self.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     text=True, encoding="utf-8", errors="replace", bufsize=1,
                                     **kwargs)
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def pid(self) -> int:
        return self.proc.pid

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            self.last_lines = (self.last_lines + [line])[-20:]
            if self.watch_for and self.watch_for in line:
                self.seen.set()
            log(self.name, line)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.alive():
            kill_tree(self.pid)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def reason(self) -> str:
        """The last meaningful output line, for a failure message."""
        for line in reversed(self.last_lines):
            low = line.lower()
            if any(w in low for w in ("error", "fail", "couldn't", "could not", "unable", "address")):
                return line.strip()[:200]
        return (self.last_lines[-1].strip()[:200] if self.last_lines else "no output")


class Supervisor:
    def __init__(self, open_browser: bool = True):
        self.open_browser = open_browser
        self.children: dict[str, Child] = {}
        self.summary: list[tuple[str, bool, str]] = []
        self.app_workers: dict[str, Child] = {}
        self.next_worker = 1
        self.stopping = False
        RUN.mkdir(exist_ok=True)
        self.stop_file = RUN / f"stop-{os.getpid()}"
        for old in RUN.glob("stop-*"):
            try:
                old.unlink()
            except OSError:
                pass
        self.env = {**env_file(), **os.environ, "PYTHONIOENCODING": "utf-8",
                    "PYTHONUNBUFFERED": "1", "RUN_STOP_FILE": str(self.stop_file)}
        self.engine = None
        self.plan: dict = {}
        self.limit_override: Optional[int] = None
        self.paused = False
        self.peak_worker_gb = 0.0

    # ------------------------------------------------------------------ startup steps
    def step(self, component: str, ok: bool, seconds: float, detail: str = "", means: str = "") -> bool:
        tail = f": {detail}" if detail else ""
        log("run", f"{component} [{'success' if ok else 'failure'}] ({seconds:.1f} s){tail}")
        self.summary.append((component, ok, detail if ok else means or detail))
        return ok

    def local_model(self, key: str, label: str, means: str) -> None:
        url = setting(f"{key}_BASE_URL", "http://localhost:8000" if key == "KEV" else "http://localhost:8080").rstrip("/")
        port = port_of(url)
        cmd_text = setting(f"{key}_COMMAND")
        model = next((p for p in shlex.split(cmd_text, posix=not WINDOWS) if "GGUF" in p), label) if cmd_text else label
        t0 = time.time()
        if answers(f"{url}/health"):
            self.step(f"{label} on :{port}", True, time.time() - t0, f"already running at {url}, reused (left running on exit)")
            return
        if port_in_use(port):
            self.step(f"{label} on :{port}", False, time.time() - t0,
                      f"port {port} is taken by a program that doesn't answer {label}'s health check", means)
            return
        if not cmd_text:
            self.step(f"{label} on :{port}", False, time.time() - t0, f"{key}_COMMAND is not set", means)
            return
        argv = shlex.split(cmd_text, posix=not WINDOWS)
        cmd_port = next((int(argv[i + 1]) for i, a in enumerate(argv[:-1]) if a == "--port"
                         and argv[i + 1].isdigit()), None)
        if cmd_port is not None and cmd_port != port:
            self.step(f"{label} on :{port}", False, time.time() - t0,
                      f"{key}_COMMAND starts {label} on port {cmd_port}, but {key}_BASE_URL is {url} "
                      f"(port {port})", means)
            return
        exe = shutil.which(argv[0])
        if exe is None:
            self.step(f"{label} on :{port}", False, time.time() - t0, f"{argv[0]} is not on the PATH", means)
            return
        log("run", f"starting {label} ({model.split('/')[-1]})…")
        child = Child(label.lower(), [exe] + argv[1:], self.env, port=port)
        self.children[label.lower()] = child
        timeout = float(setting("LOCAL_MODEL_START_SECONDS", "120"))
        while time.time() - t0 < timeout:
            if not child.alive():
                self.step(f"{label} on :{port}", False, time.time() - t0,
                          f"{argv[0]} exited ({child.reason()})", means)
                self.children.pop(label.lower(), None)
                return
            if answers(f"{url}/health"):
                self.step(f"{label} on :{port}", True, time.time() - t0, f"ready at {url}")
                return
            time.sleep(0.5)
        self.step(f"{label} on :{port}", False, time.time() - t0, "no answer to the health check", means)

    def school_server(self) -> None:
        sys.path.insert(0, str(ROOT))
        from loan_system import llm
        t0 = time.time()
        means = "chat and the vision fallback unavailable"
        if not llm.available():
            self.step("school server", False, time.time() - t0, "no answer to /api/tags", means)
            return
        model = llm.active_model()
        threading.Thread(target=lambda: llm.tool_models(refresh=True), daemon=True).start()  # chat chips
        if llm.is_loaded(model):
            self.step("school server", True, time.time() - t0, f"answers; {model} already loaded")
            return
        self.step("school server", True, time.time() - t0, f"answers; {model} not loaded, warming it in the background")

        def warm():
            w0 = time.time()
            log("run", f"warming {model} on the school server…")
            try:
                llm.warm_up(model)
                log("run", f"warm-up of {model} [success] ({time.time() - w0:.1f} s)")
            except Exception as exc:  # noqa: BLE001
                log("run", f"warm-up of {model} [failure] ({time.time() - w0:.1f} s): {exc}")
        threading.Thread(target=warm, daemon=True).start()

    def worker_main(self) -> None:
        t0 = time.time()
        child = self._start_worker("worker-main", "main")
        ok = child.seen.wait(timeout=60) and child.alive()
        self.step("worker-main", bool(ok), time.time() - t0,
                  f"pid {child.pid}" if ok else f"didn't start ({child.reason()})",
                  "no timers, outbox, reviewer decisions or approvals are processed")

    def streamlit(self) -> bool:
        port = int(setting("DASHBOARD_PORT", "8501"))
        url = f"http://localhost:{port}"
        t0 = time.time()
        if port_in_use(port):
            return self.step("streamlit", False, 0, f"port {port} is already taken", "no dashboard")
        child = Child("streamlit", [sys.executable, "-m", "streamlit", "run", str(ROOT / "app" / "Home.py"),
                                    "--server.headless", "true", "--server.port", str(port)],
                      self.env, port=port)
        self.children["streamlit"] = child
        while time.time() - t0 < 90:
            if not child.alive():
                return self.step("streamlit", False, time.time() - t0, f"exited ({child.reason()})", "no dashboard")
            if answers(f"{url}/_stcore/health"):
                self.step("streamlit", True, time.time() - t0, f"answers at {url}")
                if self.open_browser:
                    b0 = time.time()
                    log("run", f"opening {url}")
                    try:
                        ok = webbrowser.open(url)
                    except Exception:  # noqa: BLE001
                        ok = False
                    self.step("browser", bool(ok), time.time() - b0, url if ok else "no default browser found",
                              f"open {url} by hand")
                return True
            time.sleep(0.5)
        return self.step("streamlit", False, time.time() - t0, "no answer to the health check", "no dashboard")

    def mlflow(self) -> None:
        if setting("MLFLOW_ENABLED", "false").strip().lower() != "true":
            return
        port = int(setting("MLFLOW_PORT", "5000"))
        t0 = time.time()
        means = "no tracing"
        if port_in_use(port):
            self.step("mlflow", False, 0, f"port {port} is already taken", means)
            return
        store = setting("MLFLOW_TRACKING_URI", f"sqlite:///{(ROOT / 'mlflow' / 'mlflow.db').as_posix()}")
        (ROOT / "mlflow").mkdir(exist_ok=True)
        child = Child("mlflow", [sys.executable, "-m", "mlflow", "ui", "--port", str(port),
                                 "--backend-store-uri", store], self.env, port=port)
        self.children["mlflow"] = child
        while time.time() - t0 < 90:
            if not child.alive():
                self.step("mlflow", False, time.time() - t0, f"exited ({child.reason()})", means)
                return
            if answers(f"http://localhost:{port}/health"):
                self.step("mlflow", True, time.time() - t0, f"UI at http://localhost:{port}")
                return
            time.sleep(0.5)
        self.step("mlflow", False, time.time() - t0, "no answer to the health check", means)

    def print_summary(self) -> None:
        log("run", "startup summary:")
        for component, ok, text in self.summary:
            log("run", f"  {component:18} [{'success' if ok else 'failure'}]  {text}")

    # ------------------------------------------------------------------ workers
    def _start_worker(self, wid: str, role: str) -> Child:
        child = Child(wid, [sys.executable, "-W", "ignore", str(ROOT / "worker.py"), "--role", role, "--id", wid],
                      self.env, role=role, watch_for=f"{wid} ")
        if role == "app":
            self.app_workers[wid] = child
        else:
            self.children[wid] = child
        return child

    def _db(self):
        if self.engine is None:
            sys.path.insert(0, str(ROOT))
            from loan_system.db import get_engine
            self.engine = get_engine()
            from loan_system import auth   # the administrator, from ADMIN_USERNAME/ADMIN_PASSWORD
            made = auth.ensure_admin(self.engine)
            if made:
                log("run", made)
        return self.engine

    def refresh_plan(self) -> None:
        from loan_system import resources
        main = self.children.get("worker-main")
        self.plan = resources.plan(self._db(), setting("KEV_BASE_URL", "http://localhost:8000"),
                                   limit_override=self.limit_override)
        if self.peak_worker_gb:
            self.plan["resources"]["application_worker_peak_gb"] = round(self.peak_worker_gb, 3)
        self.plan["main_pid"] = main.pid if main else None

    def apply_controls(self) -> None:
        """Worker controls are events the dashboard or workers.py recorded (rule 16)."""
        from loan_system import events
        from sqlalchemy.orm import Session
        from loan_system.db import Control, log as audit, utcnow
        engine = self._db()
        from loan_system import emergency
        while (ev := events.claim_next(engine, only=emergency.TYPES, worker_id="supervisor")) is not None:
            with Session(engine) as s:
                result = emergency.apply(s, ev)
                s.commit()
            events.finish(engine, ev.id, "rejected" if result.startswith("refused") else "done",
                          error=result if result.startswith("refused") else None)
            log("run", f"{ev.type}: {result}")
        while (ev := events.claim_next(engine, only=events.SUPERVISOR_TYPES, worker_id="supervisor")) is not None:
            who = (ev.payload or {}).get("by") or (ev.payload or {}).get("officer") or ev.source
            with Session(engine) as s:
                if ev.type == "workers_limit":
                    value = (ev.payload or {}).get("limit")
                    self.limit_override = None if value in (None, "auto") else max(1, int(value))
                    self._control(s, Control, "workers_limit", value, who, utcnow)
                    what = f"limit set to {value}"
                elif ev.type in ("workers_pause", "workers_resume"):
                    self.paused = ev.type == "workers_pause"
                    self._control(s, Control, "workers_paused", self.paused, who, utcnow)
                    what = "paused starting new application workers" if self.paused else "resumed"
                else:
                    value = int((ev.payload or {}).get("n") or 1)
                    self._control(s, Control, "workers_selected", value, who, utcnow)
                    what = f"workers for the next run set to {value}"
                audit(s, "workers", f"human:{who}" if who not in ("dashboard", "cli") else who,
                      f"workers control: {what}", None, event_id=ev.event_id)
                s.commit()
            events.finish(engine, ev.id, "done")
            log("run", f"workers control from {who}: {what}")
            self.refresh_plan()

    @staticmethod
    def _control(s, Control, key, value, who, utcnow) -> None:
        row = s.get(Control, key)
        if row is None:
            row = Control(key=key)
            s.add(row)
        row.value, row.updated_at, row.updated_by = value, utcnow(), who

    def _batch_cap(self) -> Optional[int]:
        """The oldest waiting application event's `max_workers` (bulk intake), if any."""
        from sqlalchemy import text
        with self._db().connect() as c:
            row = c.execute(text("SELECT payload FROM events WHERE status = 'pending' AND type = "
                                 "'application_submitted' ORDER BY id LIMIT 1")).first()
        if not row:
            return None
        payload = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
        cap = payload.get("max_workers")
        return int(cap) if cap else None

    def _busy(self) -> set[str]:
        from sqlalchemy import text
        with self._db().connect() as c:
            return {r[0] for r in c.execute(text(
                "SELECT DISTINCT worker_id FROM events WHERE status = 'processing' AND worker_id IS NOT NULL"))}

    def manage_workers(self) -> None:
        from loan_system import events
        engine = self._db()
        for wid, child in list(self.app_workers.items()):
            if not child.alive():
                log("run", f"{wid} exited (code {child.proc.returncode})")
                self.app_workers.pop(wid)
                try:
                    Path(f"{self.stop_file}-{wid}").unlink()
                except OSError:
                    pass
            else:
                from loan_system import resources
                gb = resources.process_gb(child.pid)
                if gb and gb > self.peak_worker_gb:
                    self.peak_worker_gb = gb
        main = self.children.get("worker-main")
        if main is not None and not main.alive() and not self.stopping:
            log("run", "worker-main stopped unexpectedly; starting it again")
            self._start_worker("worker-main", "main")
        limit = self.plan.get("limit", 1)
        cap = self._batch_cap()
        allowed = min(limit, cap) if cap else limit
        running = [w for w, c in self.app_workers.items() if c.alive()]
        stopping = [w for w in running if Path(f"{self.stop_file}-{w}").exists()]
        active = [w for w in running if w not in stopping]
        # Lowering the limit or pausing never stops a worker mid-application: the extra workers
        # (the newest first) exit after their current application.
        from sqlalchemy.orm import Session as _S
        from loan_system import emergency
        with _S(engine) as s:
            stopped = emergency.active(s)
        keep = 0 if (self.paused or stopped) else allowed
        for w in sorted(active, key=lambda x: int(x.split("-")[1]), reverse=True)[:max(0, len(active) - keep)]:
            Path(f"{self.stop_file}-{w}").write_text("stop after the current application")
            log("run", f"{w} will exit after its current application "
                       f"({'emergency stop' if stopped else 'paused' if self.paused else f'limit {allowed}'})")
            active.remove(w)
        if self.paused or stopped:
            return
        pending = events.pending_count(engine, events.APPLICATION_TYPES)
        busy = self._busy()
        idle = [w for w in active if w not in busy]
        if pending > len(idle) and len(running) < allowed:
            wid = f"worker-{self.next_worker}"
            self.next_worker += 1
            child = self._start_worker(wid, "app")
            log("run", f"{wid} started (pid {child.pid}): {pending} application(s) waiting, "
                       f"{len(running) + 1} of at most {allowed} application workers")

    def publish_state(self) -> None:
        from sqlalchemy.orm import Session
        from loan_system.db import Control, utcnow
        busy = self._busy()
        from sqlalchemy import text
        with self._db().connect() as c:
            claimed = {r[0]: (r[1], r[2], r[3]) for r in c.execute(text(
                "SELECT worker_id, event_id, application_id, type FROM events WHERE status = 'processing' "
                "AND worker_id IS NOT NULL"))}
        workers = []
        for wid, child in [("worker-main", self.children.get("worker-main"))] + list(self.app_workers.items()):
            if child is None or not child.alive():
                continue
            ev = claimed.get(wid)
            workers.append({"id": wid, "pid": child.pid, "role": child.role,
                            "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(child.started_at)),
                            "event_id": ev[0] if ev else None, "application_id": ev[1] if ev else None,
                            "busy": wid in busy})
        state = {"pid": os.getpid(), "heartbeat": time.time(), "paused": self.paused,
                 "limit_override": self.limit_override, "plan": self.plan, "workers": workers}
        with Session(self._db()) as s:
            self._control(s, Control, "supervisor_state", state, "supervisor", utcnow)
            s.commit()

    # ------------------------------------------------------------------ run and stop
    def run(self) -> int:
        log("run", f"supervisor starting (pid {os.getpid()}); Ctrl+C stops everything")
        self.local_model("KEV", "Kev", "cases are recommended refer with KEV_UNAVAILABLE")
        self.local_model("D1", "d1", "the document check is skipped")
        self.school_server()
        self.worker_main()
        self.refresh_plan()
        p = self.plan
        log("run", f"resources: {p['resources']['cores']} cores, {p['resources']['memory_available_gb']} GB "
                   f"of {p['resources']['memory_total_gb']} GB memory free, GPU "
                   f"{p['resources']['gpu'] or 'none'}; application workers: limit {p['limit']} "
                   f"({p['limit_reason']}); suggested {p['suggested']} ({p['suggested_reason']})")
        if not self.streamlit():
            log("run", "Streamlit didn't start, so the startup stops")
            self.print_summary()
            self.shutdown()
            return 1
        self.mlflow()
        self.print_summary()
        last_plan = time.time()
        while True:
            try:
                self.apply_controls()
                self.manage_workers()
                if time.time() - last_plan > 60:
                    self.refresh_plan()
                    last_plan = time.time()
                self.publish_state()
            except Exception as exc:  # noqa: BLE001 - the supervisor keeps going
                log("run", f"supervisor cycle error: {type(exc).__name__}: {exc}")
            time.sleep(1)

    def shutdown(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        log("run", "stopping: workers finish or release their current event…")
        self.stop_file.write_text("stop")
        grace = float(setting("WORKER_STOP_GRACE_SECONDS", "30"))
        workers = dict(self.app_workers)
        if "worker-main" in self.children:
            workers["worker-main"] = self.children.pop("worker-main")
        t0 = time.time()
        while time.time() - t0 < grace and any(c.alive() for c in workers.values()):
            time.sleep(0.3)
        from loan_system import events
        for wid, child in workers.items():
            if child.alive():
                child.stop()
                released = events.release(self._db(), wid) if self.engine is not None else []
                log("run", f"{wid} stopped while busy; event(s) released to pending: {released or 'none'}")
            else:
                log("run", f"{wid} finished and exited")
        for name in ("mlflow", "streamlit", "d1", "kev"):
            child = self.children.get(name)
            if child:
                child.stop()
                free = not port_in_use(child.port) if child.port else True
                for _ in range(20):
                    if free:
                        break
                    time.sleep(0.25)
                    free = not port_in_use(child.port)
                log("run", f"{name} stopped; port {child.port} {'free' if free else 'STILL IN USE'}")
        try:
            self.stop_file.unlink()
        except OSError:
            pass
        for f in RUN.glob(f"{self.stop_file.name}-*"):
            try:
                f.unlink()
            except OSError:
                pass
        if self.engine is not None:
            try:
                from sqlalchemy.orm import Session
                from loan_system.db import Control
                with Session(self.engine) as s:
                    row = s.get(Control, "supervisor_state")
                    if row is not None:
                        row.value = {**(row.value or {}), "workers": [], "stopped": time.time()}
                        s.commit()
            except Exception:  # noqa: BLE001
                pass
        log("run", "everything run.py started is stopped")


def status() -> None:
    sys.path.insert(0, str(ROOT))
    for label, key, default in (("kev", "KEV", "http://localhost:8000"), ("d1", "D1", "http://localhost:8080")):
        url = setting(f"{key}_BASE_URL", default).rstrip("/")
        print(f"{label:10} {'answers at ' + url if answers(url + '/health') else 'not answering at ' + url}")
    port = int(setting("DASHBOARD_PORT", "8501"))
    print(f"{'dashboard':10} {'answers at' if answers(f'http://localhost:{port}/_stcore/health') else 'not answering at'} http://localhost:{port}")
    try:
        from sqlalchemy.orm import Session
        from loan_system.db import Control, get_engine
        with Session(get_engine()) as s:
            row = s.get(Control, "supervisor_state")
            state = row.value if row else None
        if state and time.time() - state.get("heartbeat", 0) < 10 and not state.get("stopped"):
            print(f"{'supervisor':10} running (pid {state['pid']}); application-worker limit "
                  f"{state['plan'].get('limit')}, suggested {state['plan'].get('suggested')}"
                  f"{', starting new workers PAUSED' if state.get('paused') else ''}")
            for w in state["workers"]:
                print(f"  {w['id']:12} pid {w['pid']:<7} {w['role']:5} since {w['started']}"
                      + (f"  event {w['event_id']}" if w.get("event_id") else "  idle"))
        else:
            print(f"{'supervisor':10} not running")
    except Exception as exc:  # noqa: BLE001
        print(f"{'supervisor':10} unknown ({exc})")


def _venv_python() -> Optional[Path]:
    exe = ROOT / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    return exe if exe.exists() else None


def main():
    venv = _venv_python()
    if venv is not None and Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        # Started with another Python (for example Anaconda's): it lacks the project's packages,
        # and every child process would use it too. Run again with the project's environment.
        print(f"[run] using the project's environment: {venv}", flush=True)
        child = subprocess.Popen([str(venv), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=str(ROOT))
        while True:
            try:
                sys.exit(child.wait())
            except KeyboardInterrupt:  # Ctrl+C reaches the child too; wait for its clean stop
                continue
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", default="start", choices=["start", "status"])
    p.add_argument("--no-browser", action="store_true", help="don't open the dashboard in the browser")
    args = p.parse_args()
    try:  # a child's line in a character the terminal can't show must never stop the supervisor
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    if args.command == "status":
        status()
        return
    sup = Supervisor(open_browser=not args.no_browser)

    def interrupt(*_):
        raise KeyboardInterrupt
    if WINDOWS and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, interrupt)  # Ctrl+Break, and the tests' stop signal
    code = 0
    try:
        code = sup.run()
    except KeyboardInterrupt:
        log("run", "Ctrl+C received")
    finally:
        sup.shutdown()
    sys.exit(code)


if __name__ == "__main__":
    main()

"""Optional local tracing with MLflow (rule 23).

Off unless MLFLOW_ENABLED=true. Then traces go to a local MLflow store (MLFLOW_TRACKING_URI,
default sqlite:///mlflow/mlflow.db in the project, git-ignored), experiment `loan_system`; the
supervisor starts the MLflow UI on MLFLOW_PORT (5000). Otherwise every span is a no-op. Tracing
can never break the app: every call here swallows its own errors, and with MLflow stopped or its
store unavailable the app runs as with tracing off. Spans carry only the values set below: text
messages, ids, counts, durations and errors, never the API key, request headers or document
images. audit_log stays the official record; each audit row written inside a span stores the
trace id (audit_log.trace_id).

Span kinds: CHAIN for a workflow run and each step, LLM for each school-server call and each Kev
and d1 request, AGENT for the A-tools Coordinator and the assistant, TOOL for each chat tool call
and each outbox send. Evaluation scripts log their results as MLflow runs (`log_run`).
"""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = "loan_system"
_mlflow = None
_ready = False


def enabled() -> bool:
    return (os.getenv("MLFLOW_ENABLED") or _env("MLFLOW_ENABLED") or "false").strip().lower() == "true"


def _env(name: str) -> Optional[str]:
    try:
        from dotenv import dotenv_values
        return dotenv_values(ROOT / ".env").get(name)
    except Exception:  # noqa: BLE001
        return None


def tracking_uri() -> str:
    return (os.getenv("MLFLOW_TRACKING_URI") or _env("MLFLOW_TRACKING_URI")
            or f"sqlite:///{(ROOT / 'mlflow' / 'mlflow.db').as_posix()}")


def _get():
    """The configured mlflow module, or None when tracing is off or unavailable."""
    global _mlflow, _ready
    if _ready:
        return _mlflow
    _ready = True
    if not enabled():
        return None
    try:
        os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
        # an MLflow server that is stopped or unreachable must fail fast, not retry for minutes
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "5")
        import mlflow
        uri = tracking_uri()
        if uri.startswith("sqlite:///"):
            Path(uri[len("sqlite:///"):]).parent.mkdir(parents=True, exist_ok=True)
        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(EXPERIMENT)
        _mlflow = mlflow
        import atexit
        atexit.register(flush)
    except Exception:  # noqa: BLE001 - tracing must never break the app
        _mlflow = None
    return _mlflow


def flush() -> None:
    try:
        if _mlflow is not None:
            _mlflow.flush_trace_async_logging()
    except Exception:  # noqa: BLE001
        pass


def reset() -> None:
    """Forget the configuration (tests switch MLFLOW_ENABLED)."""
    global _mlflow, _ready
    _mlflow, _ready = None, False


def _clean(value: Any) -> Any:
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, str):
        return value[:8000]
    try:
        return json.loads(json.dumps(value, default=str)[:8000])
    except Exception:  # noqa: BLE001
        return str(value)[:8000]


class _Span:
    """What a `with span(...)` block gets: set values, record an error. Always safe."""

    def __init__(self, real=None):
        self.real = real

    def set(self, **attributes) -> None:
        if self.real is None:
            return
        try:
            for k, v in attributes.items():
                if v is None:
                    continue
                if k == "input.value":
                    self.real.set_inputs({"text": _clean(v)})
                elif k == "output.value":
                    self.real.set_outputs({"text": _clean(v)})
                else:
                    self.real.set_attribute(k, _clean(v))
        except Exception:  # noqa: BLE001
            pass

    def error(self, message: str) -> None:
        if self.real is None:
            return
        try:
            self.real.set_attribute("error", str(message)[:500])
            self.real.set_status("ERROR")
        except Exception:  # noqa: BLE001
            pass


KINDS = {"CHAIN": "CHAIN", "LLM": "LLM", "AGENT": "AGENT", "TOOL": "TOOL"}


@contextmanager
def span(name: str, kind: str = "CHAIN", **attributes):
    """A span of the given kind; a no-op when tracing is off or MLflow fails."""
    mlflow = _get()
    if mlflow is None:
        yield _Span()
        return
    try:
        from mlflow.entities import SpanType
        cm = mlflow.start_span(name=name, span_type=getattr(SpanType, KINDS.get(kind, "CHAIN")))
        real = cm.__enter__()
    except Exception:  # noqa: BLE001
        yield _Span()
        return
    s = _Span(real)
    s.set(**attributes)
    try:
        yield s
    except BaseException as exc:
        s.error(f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


def current_trace_id() -> Optional[str]:
    """The trace id of the active span, or None."""
    mlflow = _get()
    if mlflow is None:
        return None
    try:
        sp = mlflow.get_current_active_span()
        return getattr(sp, "trace_id", None) or getattr(sp, "request_id", None) if sp else None
    except Exception:  # noqa: BLE001
        return None


def text_messages(messages: list[dict]) -> str:
    """Chat messages as text only (no images, no tool schemas) for an LLM span."""
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, str) and content:
            out.append(f"{m.get('role')}: {content}")
    return "\n\n".join(out)


def log_run(name: str, params: Optional[dict] = None, metrics: Optional[dict] = None,
            artifacts: Optional[list] = None) -> Optional[str]:
    """An evaluation script's result as an MLflow run (parameters, numeric metrics, result files),
    when tracing is on. Returns the run id, or None."""
    mlflow = _get()
    if mlflow is None:
        return None
    try:
        with mlflow.start_run(run_name=name) as run:
            if params:
                mlflow.log_params({k: str(v)[:500] for k, v in params.items()})
            for k, v in (metrics or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    mlflow.log_metric(k.replace(" ", "_")[:250], float(v))
            for a in artifacts or []:
                if Path(a).exists():
                    mlflow.log_artifact(str(a))
            return run.info.run_id
    except Exception:  # noqa: BLE001
        return None


def log_result_file(name: str, path, params: Optional[dict] = None) -> Optional[str]:
    """Log an evaluation result file as an MLflow run: its numeric values (up to three levels
    deep, keys joined with '.') as metrics, the file as an artifact. A no-op when tracing is off."""
    if _get() is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    metrics: dict[str, float] = {}

    def walk(x, prefix, depth):
        if depth > 3 or len(metrics) > 400:
            return
        if isinstance(x, bool):
            metrics[prefix] = float(x)
        elif isinstance(x, (int, float)):
            metrics[prefix] = float(x)
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{prefix}.{k}" if prefix else str(k), depth + 1)
    walk(data, "", 0)
    clean = {}
    for k, v in metrics.items():
        key = "".join(ch if ch.isalnum() or ch in "._-/ " else "_" for ch in k)[:250]
        clean[key] = v
    return log_run(name, params=params, metrics=clean, artifacts=[path])

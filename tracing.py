"""Optional local tracing with Phoenix (Part J; rule 23).

Off unless PHOENIX_ENABLED=true. Then spans go over OpenTelemetry to the local Phoenix server
(PHOENIX_COLLECTOR_ENDPOINT, default http://localhost:6006/v1/traces); start it with
`python -m phoenix.server.main serve`. Otherwise every span is a no-op. Tracing can never break
the app: every call here swallows its own errors. Spans carry only the attributes set below:
never the API key, request headers or page images. audit_log stays the official record; each
audit row written inside a span stores the span's trace id (audit_log.trace_id).

Span kinds (OpenInference): CHAIN for a workflow run and each step, LLM for each llm.chat call
and each Kev request, AGENT for the A-tools Coordinator and the assistant, TOOL for each tool
call and each outbox send.
"""
import json
import os
from contextlib import contextmanager
from typing import Any, Optional

_tracer = None
_provider = None
_ready = False


def enabled() -> bool:
    return (os.getenv("PHOENIX_ENABLED") or "false").strip().lower() == "true"


def _get():
    """The real tracer (registered once), or None when tracing is off or unavailable."""
    global _tracer, _provider, _ready
    if _ready:
        return _tracer
    _ready = True
    if not enabled():
        return None
    try:
        # The OpenTelemetry SDK with the OTLP/HTTP exporter, as phoenix.otel.register sets it up
        # (importing phoenix.otel itself takes about 8 seconds). The project name is the
        # resource attribute Phoenix groups traces by.
        from openinference.semconv.resource import ResourceAttributes
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT") or "http://localhost:6006/v1/traces"
        provider = TracerProvider(resource=Resource({ResourceAttributes.PROJECT_NAME:
                                                     os.getenv("PHOENIX_PROJECT_NAME") or "loan_system"}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=3)))
        _tracer, _provider = provider.get_tracer("loan_system"), provider
        import atexit
        atexit.register(flush)  # spans are exported in batches; send the rest at exit
    except Exception:  # noqa: BLE001 - tracing must never break the app
        _tracer = None
    return _tracer


def flush(timeout_ms: int = 5000) -> None:
    try:
        if _provider is not None:
            _provider.force_flush(timeout_ms)
    except Exception:  # noqa: BLE001
        pass


def reset() -> None:
    """Forget the tracer (tests switch PHOENIX_ENABLED)."""
    global _tracer, _ready
    _tracer, _ready = None, False


def _clean(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)):
        return value if not isinstance(value, str) else value[:8000]
    try:
        return json.dumps(value, default=str)[:8000]
    except Exception:  # noqa: BLE001
        return str(value)[:8000]


class _Span:
    """What a `with span(...)` block gets: set attributes, record an error. Always safe."""

    def __init__(self, real=None):
        self.real = real

    def set(self, **attributes) -> None:
        if self.real is None:
            return
        try:
            for k, v in attributes.items():
                if v is not None:
                    self.real.set_attribute(k, _clean(v))
        except Exception:  # noqa: BLE001
            pass

    def error(self, message: str) -> None:
        if self.real is None:
            return
        try:
            from opentelemetry.trace import Status, StatusCode
            self.real.set_status(Status(StatusCode.ERROR, str(message)[:500]))
        except Exception:  # noqa: BLE001
            pass


@contextmanager
def span(name: str, kind: str = "CHAIN", **attributes):
    """A span of the given OpenInference kind; a no-op when tracing is off."""
    tracer = _get()
    if tracer is None:
        yield _Span()
        return
    try:
        cm = tracer.start_as_current_span(name)
        real = cm.__enter__()
    except Exception:  # noqa: BLE001
        yield _Span()
        return
    s = _Span(real)
    s.set(**{"openinference.span.kind": kind}, **attributes)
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
    """The trace id of the current span (32 hex characters), or None."""
    if _get() is None:
        return None
    try:
        from opentelemetry import trace
        ctx = trace.get_current_span().get_span_context()
        return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else None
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

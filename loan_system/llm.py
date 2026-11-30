"""One small client for the school's Ollama-compatible LLM server. Every LLM step uses it.

Rules it enforces:
- calls go only to LLM_BASE_URL, with temperature 0, num_ctx from .env, and `keep_alive`
  (LLM_KEEP_ALIVE, default 10m) so the model stays loaded on the server while the system is used;
- the certificate is checked unless LLM_VERIFY_SSL=false, which turns the check off for the
  school server only (every other client in the project verifies);
- one retry on a timeout or connection error, then a clear LLMError;
- every call, successful or not, writes an audit_log row with actor "model" (model name,
  purpose, duration, tool calls), never the API key or image contents;
- the key is never printed, logged, or included in an error message.
"""
import base64
import os
import re
import time
import warnings
from dataclasses import dataclass, field
from typing import Any, Optional

import requests
from dotenv import load_dotenv
from urllib.parse import urlparse
from urllib3.exceptions import InsecureRequestWarning
from sqlalchemy.orm import Session

from loan_system.db import PROJECT_ROOT, get_engine, log

RETRYABLE = (requests.Timeout, requests.ConnectionError)


class LLMError(RuntimeError):
    """The LLM could not be reached or returned an unusable response."""


@dataclass
class LLMResponse:
    content: str
    thinking: str
    tool_calls: list[dict]
    model: str
    duration_seconds: float
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    message: dict = field(default_factory=dict)  # the assistant message, to append to history


def settings() -> dict[str, Any]:
    load_dotenv(PROJECT_ROOT / ".env")
    base = (os.getenv("LLM_BASE_URL") or "").strip().rstrip("/")
    # Accept a URL that already names an endpoint (e.g. .../api/generate): keep the server root.
    base = re.sub(r"/api(/.*)?$", "", base)
    return {
        "base_url": base,
        "api_key": os.getenv("LLM_API_KEY") or "",
        "model": os.getenv("LLM_MODEL") or "",
        "model_final": os.getenv("LLM_MODEL_FINAL") or "",
        "model_active": (os.getenv("LLM_MODEL_ACTIVE") or os.getenv("LLM_MODEL") or ""),
        "num_ctx": int(os.getenv("LLM_NUM_CTX") or 32768),
        "timeout": float(os.getenv("LLM_TIMEOUT_SECONDS") or 120),
        "keep_alive": (os.getenv("LLM_KEEP_ALIVE") or "10m").strip(),
        "verify_ssl": (os.getenv("LLM_VERIFY_SSL") or "true").strip().lower() not in ("0", "false", "no", "off"),
    }


def active_model() -> str:
    """The model the dashboard uses: LLM_MODEL_ACTIVE, else LLM_MODEL."""
    return settings()["model_active"]


_SESSIONS: dict[str, requests.Session] = {}


def _school(cfg: dict) -> requests.Session:
    """The HTTP session for the school server. With LLM_VERIFY_SSL=false (its certificate doesn't
    verify) certificate checking is turned off for this session only, never globally, and the
    matching urllib3 warning is silenced only when it names this host."""
    host = urlparse(cfg["base_url"]).hostname or ""
    key = f"{host}|{cfg['verify_ssl']}"
    if key not in _SESSIONS:
        session = requests.Session()
        session.verify = cfg["verify_ssl"]
        if not cfg["verify_ssl"]:
            warnings.filterwarnings("ignore", category=InsecureRequestWarning,
                                    message=rf".*'{re.escape(host)}'.*")
        _SESSIONS[key] = session
    return _SESSIONS[key]


def _headers(cfg: dict) -> dict:
    return {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}


def _clean(text: str, cfg: dict) -> str:
    """Remove the key from any text that might reach a log or the screen."""
    return text.replace(cfg["api_key"], "<hidden>") if cfg["api_key"] else text


def available(timeout: float = 5) -> bool:
    """True if the server answers /api/tags. Used to fall back gracefully when it doesn't."""
    cfg = settings()
    if not cfg["base_url"]:
        return False
    try:
        return _school(cfg).get(f"{cfg['base_url']}/api/tags", headers=_headers(cfg),
                                timeout=timeout).ok
    except requests.RequestException:
        return False


def list_models() -> list[str]:
    cfg = settings()
    r = _school(cfg).get(f"{cfg['base_url']}/api/tags", headers=_headers(cfg), timeout=30)
    r.raise_for_status()
    return [m.get("name") for m in r.json().get("models", [])]


def loaded_models(timeout: float = 10) -> list[dict]:
    """The models loaded on the server right now (Ollama GET /api/ps): name, expires_at,
    size_vram. An empty list when the server doesn't answer."""
    cfg = settings()
    try:
        r = _school(cfg).get(f"{cfg['base_url']}/api/ps", headers=_headers(cfg), timeout=timeout)
        r.raise_for_status()
        return [{"name": m.get("name") or m.get("model"), "expires_at": m.get("expires_at"),
                 "size_vram": m.get("size_vram")} for m in r.json().get("models", [])]
    except (requests.RequestException, ValueError):
        return []


def is_loaded(model: Optional[str] = None) -> bool:
    model = model or active_model()
    return any(m["name"] == model for m in loaded_models())


def warm_up(model: Optional[str] = None, timeout: float = 300) -> float:
    """Load a model with one minimal request (Ollama: /api/generate with no prompt loads it and
    keeps it for keep_alive). Logged like any call (rule 12). Returns the seconds it took."""
    cfg = settings()
    model = model or cfg["model_active"]
    started = time.monotonic()
    details: dict[str, Any] = {"model": model, "purpose": "warm-up", "keep_alive": cfg["keep_alive"],
                               "images": 0}
    try:
        r = _school(cfg).post(f"{cfg['base_url']}/api/generate", headers=_headers(cfg), timeout=timeout,
                              json={"model": model, "keep_alive": cfg["keep_alive"]})
        r.raise_for_status()
        body = r.json()
        details["load_seconds"] = round((body.get("load_duration") or 0) / 1e9, 2)
    except (requests.RequestException, ValueError) as exc:
        details["error"] = _clean(f"{type(exc).__name__}: {exc}", cfg)[:300]
    details["duration_seconds"] = round(time.monotonic() - started, 2)
    _write_audit(None, None, "llm", "warm-up", details)
    if "error" in details:
        raise LLMError(f"warm-up of {model} failed: {details['error']}")
    return details["duration_seconds"]


CHAT_MODELS_CACHE = PROJECT_ROOT / ".run" / "chat_models.json"


def _show(cfg: dict, model: str) -> Optional[list]:
    """A model's capabilities from /api/show, or None when the server doesn't report them."""
    try:
        r = _school(cfg).post(f"{cfg['base_url']}/api/show", headers=_headers(cfg),
                              json={"model": model}, timeout=20)
        r.raise_for_status()
        caps = r.json().get("capabilities")
        return list(caps) if isinstance(caps, list) else None
    except (requests.RequestException, ValueError):
        return None


def _probe_tools(cfg: dict, model: str) -> bool:
    """No capabilities reported: one minimal request with a test tool; tool-capable only if the
    reply holds a valid call of that tool."""
    tool = {"type": "function", "function": {"name": "get_time", "description": "Current time",
                                             "parameters": {"type": "object", "properties": {}}}}
    try:
        r = _school(cfg).post(f"{cfg['base_url']}/api/chat", headers=_headers(cfg), timeout=120, json={
            "model": model, "stream": False, "keep_alive": cfg["keep_alive"], "tools": [tool],
            "messages": [{"role": "user", "content": "Call the get_time tool."}],
            "options": {"temperature": 0, "num_predict": 64}})
        calls = ((r.json().get("message") or {}).get("tool_calls") or []) if r.ok else []
        return any((c.get("function") or {}).get("name") == "get_time" for c in calls)
    except (requests.RequestException, ValueError):
        return False


def tool_models(refresh: bool = False) -> dict:
    """The school server's models that can use tools, found from the server itself: each model in
    /api/tags, its `capabilities` from /api/show (with "tools"); embedding models skipped; a
    model with no reported capabilities counts only if a test tool call works. Cached with its
    date in .run/chat_models.json; refreshed at startup (run.py) or with refresh=True."""
    import json as _json
    from datetime import datetime, timezone
    if not refresh and CHAT_MODELS_CACHE.exists():
        try:
            return _json.loads(CHAT_MODELS_CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    cfg = settings()
    out = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "models": []}
    for name in list_models():
        caps = _show(cfg, name)
        if caps is not None and "embedding" in caps:
            out["models"].append({"name": name, "tools": False, "source": "capabilities", "embedding": True})
            continue
        if caps is not None:
            out["models"].append({"name": name, "tools": "tools" in caps, "source": "capabilities",
                                  "capabilities": caps})
        else:
            out["models"].append({"name": name, "tools": _probe_tools(cfg, name), "source": "test tool call"})
    CHAT_MODELS_CACHE.parent.mkdir(exist_ok=True)
    CHAT_MODELS_CACHE.write_text(_json.dumps(out, indent=1), encoding="utf-8")
    return out


def capable(model: str, capability: str) -> bool:
    """Whether a model reports a capability ("thinking", "tools", "vision") in the cached
    /api/show results. Unknown models count as capable only of what the default model offers."""
    for m in tool_models().get("models") or []:
        if m["name"] == model:
            return capability in (m.get("capabilities") or []) or (capability == "tools" and m.get("tools"))
    return model == settings()["model_active"]


def encode_image(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _write_audit(session: Optional[Session], application_id, step, purpose, details) -> None:
    if session is not None:
        log(session, step, "model", f"llm call: {purpose}", application_id, **details)
        return
    with Session(get_engine()) as s:  # no caller transaction: record the call on its own
        log(s, step, "model", f"llm call: {purpose}", application_id, **details)
        s.commit()


def chat(messages: list[dict], **kwargs) -> "LLMResponse":
    """One LLM call (see _chat), inside an LLM span when tracing is on: model, purpose, the
    text of the messages (never images or headers), token counts, attempt and error."""
    from loan_system import tracing
    with tracing.span(f"llm: {kwargs.get('purpose')}", "LLM", **{
            "llm.model_name": kwargs.get("model") or settings()["model_active"],
            "purpose": kwargs.get("purpose"), "step": kwargs.get("step"),
            "attempt": kwargs.get("attempt", 1), "images": len(kwargs.get("images") or []),
            "input.value": tracing.text_messages(messages)}) as sp:
        try:
            r = _chat(messages, **kwargs)
        except LLMError as exc:
            sp.error(str(exc))
            sp.set(error=str(exc))
            raise
        sp.set(**{"output.value": r.content, "llm.token_count.prompt": r.input_tokens,
                  "llm.token_count.completion": r.output_tokens,
                  "duration_seconds": r.duration_seconds})
        return r


def _chat(messages: list[dict], *, purpose: str, step: str = "llm",
         model: Optional[str] = None, images: Optional[list[bytes]] = None,
         schema: Optional[dict] = None, tools: Optional[list[dict]] = None,
         think: bool = False, session: Optional[Session] = None,
         application_id: Optional[int] = None, tool_calls_so_far: int = 0,
         timeout: Optional[float] = None, attempt: int = 1,
         retry_reason: Optional[str] = None) -> LLMResponse:
    """Send one chat request and return the assistant's reply.

    images are attached to the last user message (PNG/JPG bytes). schema is a JSON schema the
    reply must follow (Ollama `format`). tools are Ollama tool definitions. The audit row goes
    into `session` if given (the caller commits), otherwise it is committed immediately.
    """
    cfg = settings()
    model = model or cfg["model_active"]
    if not cfg["base_url"] or not model:
        raise LLMError("LLM_BASE_URL and LLM_MODEL must be set in .env.")

    messages = [dict(m) for m in messages]
    if images:
        for m in reversed(messages):
            if m["role"] == "user":
                m["images"] = [encode_image(b) for b in images]
                break
    payload: dict[str, Any] = {
        "model": model, "messages": messages, "stream": False, "think": think,
        "keep_alive": cfg["keep_alive"],
        "options": {"temperature": 0, "num_ctx": cfg["num_ctx"]},
    }
    if schema is not None:
        payload["format"] = schema
    if tools:
        payload["tools"] = tools

    details: dict[str, Any] = {"model": model, "purpose": purpose, "think": think,
                               "images": len(images or []), "tools_offered": len(tools or []),
                               "tool_calls_so_far": tool_calls_so_far, "attempt": attempt}
    if retry_reason:  # invalid-output retry: the error the model is asked to fix
        details["retry_reason"] = retry_reason[:500]
    started = time.monotonic()
    error: Optional[str] = None
    body: dict = {}
    for _connection_try in (1, 2):  # one retry on a timeout or connection error
        try:
            from loan_system import guard
            guard.capture("school_server", payload)
            r = _school(cfg).post(f"{cfg['base_url']}/api/chat", json=payload,
                                  headers=_headers(cfg), timeout=timeout or cfg["timeout"])
            if not r.ok:
                error = f"server returned HTTP {r.status_code}: {_clean(r.text[:300], cfg)}"
                break
            body = r.json()
            error = None
            break
        except RETRYABLE as exc:
            error = f"{type(exc).__name__}: {_clean(str(exc), cfg)[:300]}"
            details["retried"] = True
            continue
        except (requests.RequestException, ValueError) as exc:
            error = f"{type(exc).__name__}: {_clean(str(exc), cfg)[:300]}"
            break
    duration = round(time.monotonic() - started, 2)
    details["duration_seconds"] = duration

    if error is not None:
        details["error"] = error
        _write_audit(session, application_id, step, purpose, details)
        raise LLMError(f"LLM call failed ({purpose}, model {model}): {error}")

    message = body.get("message") or {}
    tool_calls = message.get("tool_calls") or []
    details.update(tool_calls_returned=len(tool_calls),
                   tool_names=[c.get("function", {}).get("name") for c in tool_calls],
                   input_tokens=body.get("prompt_eval_count"),  # Ollama prompt_eval_count
                   output_tokens=body.get("eval_count"))  # Ollama eval_count
    _write_audit(session, application_id, step, purpose, details)
    return LLMResponse(content=message.get("content") or "", thinking=message.get("thinking") or "",
                       tool_calls=tool_calls, model=body.get("model", model),
                       duration_seconds=duration, input_tokens=body.get("prompt_eval_count"),
                       output_tokens=body.get("eval_count"), message=message)

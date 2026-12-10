"""OpenAI-compatible server: a local drop-in provider.

Implements `/v1/models` and `/v1/chat/completions` with usage,
`x-ratelimit-*` headers, SSE streaming, and `reasoning_effort`.
Runs in `mock` mode by default; `--upstream` proxies to a real provider and
records its rate limits; `--antigravity` bridges Cloud Code Assist.

    python3 -m openai_proxy.server --port 8787
    python3 -m openai_proxy.server --upstream https://api.openai.com \\
        --upstream-key "$OPENAI_API_KEY"
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

try:  # module run: python3 -m openai_proxy.server
    from .antigravity import (
        BASE_URL,
        AntigravityClient,
        AntigravityError,
        ModelInfo,
        TokenProvider,
        base_model_id,
        candidate_finish,
        collapse_models,
        content_text,
        extract_tool_calls,
        load_cli_models,
        load_credentials,
        make_tool_call,
        merge_models,
        requested_tool_names,
        resolve_model_id,
        response_text,
        to_gemini_request,
        tool_calls_from_text,
        usage_from,
    )
except ImportError:  # script run: python3 openai_proxy/server.py
    from antigravity import (  # type: ignore[no-redef]
        BASE_URL,
        AntigravityClient,
        AntigravityError,
        ModelInfo,
        TokenProvider,
        base_model_id,
        candidate_finish,
        collapse_models,
        content_text,
        extract_tool_calls,
        load_cli_models,
        load_credentials,
        make_tool_call,
        merge_models,
        requested_tool_names,
        resolve_model_id,
        response_text,
        to_gemini_request,
        tool_calls_from_text,
        usage_from,
    )

try:  # module run: python3 -m openai_proxy.server
    from .request_log import RequestLog, usage_summary
except ImportError:  # script run: python3 openai_proxy/server.py
    from request_log import RequestLog, usage_summary  # type: ignore[no-redef]

VERSION = "0.1.0"
WINDOW_SECONDS = 60.0
MOCK_ORG = "org-mock"
OPENAI_VERSION = "2020-10-01"
SYSTEM_FINGERPRINT = "fp_mock_0001"
MAX_BODY_BYTES = 10 * 1024 * 1024


def default_log_path() -> str:
    """Journal location unless --log-file or $OPENAI_PROXY_LOG overrides it."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "openai-proxy", "requests.jsonl")


DASHBOARD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
_DASHBOARD_CACHE: dict[str, Any] = {"mtime": None, "body": b""}


def dashboard_page() -> bytes:
    """Read dashboard.html, reloading it when the file changes."""
    try:
        mtime = os.stat(DASHBOARD_PATH).st_mtime_ns
        if _DASHBOARD_CACHE["mtime"] != mtime:
            with open(DASHBOARD_PATH, "rb") as handle:
                _DASHBOARD_CACHE["body"] = handle.read()
            _DASHBOARD_CACHE["mtime"] = mtime
        return _DASHBOARD_CACHE["body"]
    except OSError:
        return b"<!doctype html><title>dashboard</title><p>dashboard.html is missing</p>"


# Reasoning tokens reported in usage for each effort level in mock mode.
REASONING_TOKENS = {"minimal": 0, "low": 128, "medium": 512, "high": 2048}


# --- model catalog ----------------------------------------------------------


@dataclass(frozen=True)
class ModelSpec:
    """Model metadata: context window, allowed effort levels, and rate limits."""

    id: str
    created: int
    context: int
    efforts: tuple[str, ...]
    rpm: int
    tpm: int
    owned_by: str = "openai"


MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("gpt-5", 1754870400, 400_000, ("minimal", "low", "medium", "high"), 500, 500_000),
    ModelSpec("gpt-5-mini", 1754870400, 400_000, ("minimal", "low", "medium", "high"), 1_000, 2_000_000),
    ModelSpec("gpt-5-nano", 1754870400, 400_000, ("minimal", "low", "medium", "high"), 2_000, 4_000_000),
    ModelSpec("o4-mini", 1745020800, 200_000, ("low", "medium", "high"), 500, 500_000),
)
MODELS_BY_ID = {spec.id: spec for spec in MODELS}


# --- state and rate limits --------------------------------------------------


@dataclass
class Config:
    api_key: str | None = None
    upstream: str | None = None
    upstream_key: str | None = None
    rpm_scale: float = 1.0
    tpm_scale: float = 1.0
    chunk_delay: float = 0.0
    antigravity: bool = False
    antigravity_base: str | None = None
    antigravity_client: Any = None
    project: str | None = None
    token_file: str | None = None
    # JSONL journal for the dashboard. None keeps it in memory only.
    log_file: str | None = None
    # Extra source to merge into the live catalog. None uses `fetchAvailableModels` only.
    cli_models: Any = None


class Window:
    """Sliding 1-minute window for request or token rate limits."""

    def __init__(self, limit: int, window: float = WINDOW_SECONDS) -> None:
        self.limit = limit
        self.window = window
        self.used = 0
        self.reset_at = time.monotonic() + window

    def _roll(self, now: float) -> None:
        if now >= self.reset_at:
            self.used = 0
            self.reset_at = now + self.window

    def remaining(self) -> int:
        self._roll(time.monotonic())
        return max(0, self.limit - self.used)

    def reset_in(self) -> float:
        self._roll(time.monotonic())
        return max(0.0, self.reset_at - time.monotonic())

    def try_take(self, amount: int) -> bool:
        self._roll(time.monotonic())
        if self.used + amount > self.limit:
            return False
        self.used += amount
        return True

    def take(self, amount: int) -> None:
        self._roll(time.monotonic())
        self.used = min(self.limit, self.used + amount)


class State:
    """Shared server state: rate-limit windows and latest upstream headers."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.lock = threading.Lock()
        self._windows: dict[str, tuple[Window, Window]] = {}
        self.upstream_limits: dict[str, dict[str, str]] = {}
        self.requests_total = 0

    def _windows_locked(self, spec: ModelSpec) -> tuple[Window, Window]:
        pair = self._windows.get(spec.id)
        if pair is None:
            rpm = max(1, int(spec.rpm * self.config.rpm_scale))
            tpm = max(1, int(spec.tpm * self.config.tpm_scale))
            pair = (Window(rpm), Window(tpm))
            self._windows[spec.id] = pair
        return pair

    def admit(self, spec: ModelSpec, prompt_tokens: int) -> tuple[bool, str]:
        """Check rate limits before replying: requests first, then prompt tokens."""
        with self.lock:
            requests_window, tokens_window = self._windows_locked(spec)
            if not requests_window.try_take(1):
                return False, "requests"
            if tokens_window.remaining() < prompt_tokens:
                return False, "tokens"
            tokens_window.take(prompt_tokens)
            return True, ""

    def charge_tokens(self, spec: ModelSpec, tokens: int) -> None:
        with self.lock:
            _, tokens_window = self._windows_locked(spec)
            tokens_window.take(tokens)

    def snapshot(self, spec: ModelSpec) -> dict[str, float]:
        with self.lock:
            requests_window, tokens_window = self._windows_locked(spec)
            return {
                "limit_requests": requests_window.limit,
                "remaining_requests": requests_window.remaining(),
                "reset_requests_in": requests_window.reset_in(),
                "limit_tokens": tokens_window.limit,
                "remaining_tokens": tokens_window.remaining(),
                "reset_tokens_in": tokens_window.reset_in(),
            }


# --- tokens and text --------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Rough token estimate without a tokenizer: ~4 characters per token."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def prompt_tokens_for(messages: list[Any], tools: Any) -> int:
    total = 3
    for message in messages:
        if not isinstance(message, dict):
            continue
        total += 4
        total += estimate_tokens(content_text(message.get("content")))
        total += estimate_tokens(str(message.get("role", "")))
    if tools:
        total += estimate_tokens(json.dumps(tools, ensure_ascii=False))
    return total


def request_texts(body: dict) -> tuple[str, str, str]:
    """Return (system prompt, last user message, full prompt) for the journal."""
    system: list[str] = []
    users: list[str] = []
    parts: list[str] = []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        text = content_text(message.get("content"))
        if not text:
            continue
        if role == "system":
            system.append(text)
        elif role == "user":
            users.append(text)
        parts.append(f"{role}: {text}")
    return "\n\n".join(system), (users[-1] if users else ""), "\n".join(parts)


def build_reply(spec: ModelSpec, effort: str, messages: list[Any]) -> str:
    user_texts = [
        content_text(message.get("content"))
        for message in messages
        if isinstance(message, dict) and message.get("role") == "user"
    ]
    last = re.sub(r"\s+", " ", user_texts[-1]).strip() if user_texts else ""
    if len(last) > 180:
        last = last[:180] + "…"
    return (
        f"[mock:{spec.id}] effort={effort}, messages={len(messages)}.\n"
        f"last user text: {last!r}\n"
        "answer generated locally by openai-proxy; no upstream was called."
    )


def split_words(text: str, size: int = 4) -> list[str]:
    words = re.findall(r"\S+\s*", text)
    return ["".join(words[index : index + size]) for index in range(0, len(words), size)]


def fmt_duration(seconds: float) -> str:
    if seconds <= 0:
        return "0s"
    if seconds < 1:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    rest = int(round(seconds - minutes * 60))
    if rest >= 60:
        minutes += 1
        rest = 0
    return f"{minutes}m{rest}s"


class AntigravityBackend:
    """Translates OpenAI requests into v1internal and back."""

    MODEL_TTL_SECONDS = 300.0
    # `agy usage` spawns the CLI and makes a network request, so cache it briefly.
    LIMITS_TTL_SECONDS = 60.0

    def __init__(self, client: AntigravityClient, cli_models: Any = None) -> None:
        self.client = client
        # Server catalog omits model families disabled for the account while the
        # CLI still lists them (`gemini-4-neon-*`, etc.), so `/v1/models` merges
        # both lists. None skips the CLI call.
        self._cli_models = cli_models
        self._lock = threading.Lock()
        self._models: list[ModelInfo] = []
        self._models_at = 0.0
        self._limits: dict | None = None
        self._limits_at = 0.0

    def models(self) -> list[ModelInfo]:
        with self._lock:
            fresh = self._models and (time.monotonic() - self._models_at) < self.MODEL_TTL_SECONDS
            if fresh:
                return self._models
            try:
                live = self.client.models()
            except AntigravityError:
                if not self._models:
                    raise  # first fetch failed — surface the error directly
                return self._models
            extra = self._cli_models() if self._cli_models is not None else []
            self._models = merge_models(live, extra)
            self._models_at = time.monotonic()
            return self._models

    def limits(self) -> dict:
        """Account quota: model groups, each with 5h and weekly windows."""
        with self._lock:
            fresh = (
                self._limits is not None
                and (time.monotonic() - self._limits_at) < self.LIMITS_TTL_SECONDS
            )
            if fresh:
                return self._limits
            fetched = self.client.limits()
            self._limits = fetched
            self._limits_at = time.monotonic()
            return fetched

    def listing(self) -> list[ModelInfo]:
        """Catalog for /v1/models: base IDs without effort suffixes."""
        return collapse_models(self.models())

    def resolve(self, body: dict) -> str:
        """Resolve model ID with thinking level from `reasoning_effort`."""
        model = require_model(body)
        known = [item.id for item in self.models()]
        resolved = resolve_model_id(model, body.get("reasoning_effort"), known)
        if resolved not in known:
            raise AntigravityError(
                f"The model `{model}` does not exist or you do not have access to it.",
                status=404,
                code="model_not_found",
            )
        return resolved

    def complete(self, body: dict) -> dict:
        model = self.resolve(body)
        payload = self.client.generate(model, to_gemini_request(body))
        text, reasoning = response_text(payload)
        calls = extract_tool_calls(payload)
        if not calls:
            calls, text = fallback_tool_calls(body, text)
        content: Any = text if text else (None if calls else "")
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if reasoning:
            message["reasoning_content"] = reasoning
        if calls:
            message["tool_calls"] = [make_tool_call(call) for call in calls]
        usage = usage_from(payload) or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return {
            "id": "chatcmpl-" + uuid.uuid4().hex[:24],
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if calls else candidate_finish(payload) or "stop",
                    "logprobs": None,
                }
            ],
            "usage": usage,
            "system_fingerprint": SYSTEM_FINGERPRINT,
        }

    def stream(self, body: dict) -> Iterator[dict]:
        model = self.resolve(body)
        finish = "stop"
        usage: dict | None = None
        calls_seen = False
        # Hold text until stream end when tools are declared so a text-formatted
        # tool call can still be converted into native tool_calls.
        buffering = bool(requested_tool_names(body))
        buffer: list[str] = []

        for payload in self.client.stream(model, to_gemini_request(body)):
            text, reasoning = response_text(payload)
            if reasoning:
                yield {"reasoning": reasoning}
            if text:
                if buffering:
                    buffer.append(text)
                    if sum(len(piece) for piece in buffer) >= TOOL_CALL_BUFFER_CHARS:
                        buffering = False
                        yield {"text": "".join(buffer)}
                        buffer.clear()
                else:
                    yield {"text": text}
            calls = extract_tool_calls(payload)
            if calls:
                calls_seen = True
                yield {"tool_calls": [make_tool_call(call) for call in calls]}
            reason = candidate_finish(payload)
            if reason:
                finish = reason
            current = usage_from(payload)
            if current:
                usage = current

        pending = "".join(buffer)
        if pending:
            if calls_seen:
                calls, rest = [], pending
            else:
                calls, rest = fallback_tool_calls(body, pending)
            if calls:
                calls_seen = True
                yield {"tool_calls": [make_tool_call(call) for call in calls]}
            if rest:
                yield {"text": rest}

        if calls_seen:
            finish = "tool_calls"
        yield {"finish": finish, "usage": usage}


def require_model(body: dict) -> str:
    """Validate OpenAI request fields the bridge cannot silently adapt."""
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise AntigravityError(
            "you must provide a model parameter",
            status=400,
            code="missing_required_parameter",
        )
    if (body.get("n") or 1) != 1:
        raise AntigravityError("'n' other than 1 is not supported", status=400, code="unsupported_value")
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise AntigravityError("'tools' must be an array", status=400, code="invalid_value")
        for tool in tools:
            if not isinstance(tool, dict) or tool.get("type") != "function":
                raise AntigravityError(
                    "only 'function' tools are supported", status=400, code="unsupported_value"
                )
            function = tool.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if not isinstance(name, str) or not name:
                raise AntigravityError(
                    "each tool must have a function.name", status=400, code="invalid_value"
                )
    return model


TOOL_CALL_BUFFER_CHARS = 2000


def fallback_tool_calls(body: dict, text: str) -> tuple[list[dict], str]:
    """Convert text-formatted tool calls into native tool_calls when possible."""
    if not text:
        return [], text
    names = requested_tool_names(body)
    if not names:
        return [], text
    if body.get("tool_choice") == "none":
        return [], text
    if isinstance(body.get("response_format"), dict):
        return [], text
    return tool_calls_from_text(text, names)


def build_antigravity_client(config: "Config") -> AntigravityClient:
    tokens = TokenProvider(loader=lambda: load_credentials(config.token_file))
    return AntigravityClient(
        tokens,
        base=config.antigravity_base or BASE_URL,
        project=config.project,
    )


# --- HTTP ------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = f"openai-proxy/{VERSION}"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> State:
        return self.server.state  # type: ignore[attr-defined]

    @property
    def logbook(self) -> RequestLog:
        return self.server.log  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write("%s %s\n" % (self.address_string(), format % args))

    # -- responses --

    def _send_json(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except BrokenPipeError:
            pass

    def _error(
        self,
        status: int,
        message: str,
        *,
        type_: str = "invalid_request_error",
        code: str | None = None,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        payload = {"error": {"message": message, "type": type_, "param": param, "code": code}}
        self._send_json(status, payload, headers)

    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(b"%X\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    # -- helpers --

    def _authorized(self) -> bool:
        if self.state.config.upstream:
            return True
        api_key = self.state.config.api_key
        if not api_key:
            return True
        header = self.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if token == api_key:
            return True
        shown = f"sk-...{token[-4:]}" if len(token) > 8 else "(none)"
        self._error(401, f"Incorrect API key provided: {shown}.", code="invalid_api_key")
        return False

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        return self.rfile.read(min(length, MAX_BODY_BYTES))

    def _mode(self) -> str:
        if self.state.config.antigravity:
            return "antigravity"
        return "proxy" if self.state.config.upstream else "mock"

    @property
    def antigravity(self) -> "AntigravityBackend | None":
        return getattr(self.server, "antigravity", None)

    # -- dashboard --

    def _serve_dashboard(self) -> None:
        body = dashboard_page()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _dashboard_overview(self) -> None:
        params = parse_qs(urlparse(self.path).query)

        def value(name: str, default: str = "") -> str:
            values = params.get(name) or []
            return values[0] if values else default

        try:
            limit = max(1, min(200, int(value("limit", "50"))))
        except ValueError:
            limit = 50
        try:
            offset = max(0, int(value("offset", "0")))
        except ValueError:
            offset = 0
        records, total = self.logbook.list_records(
            limit=limit,
            offset=offset,
            query=value("q"),
            model=value("model"),
            status=value("status"),
        )
        summary = self.logbook.summary()
        models = summary.pop("models", [])
        self._send_json(
            200,
            {
                "object": "overview",
                "mode": self._mode(),
                "version": VERSION,
                "server_time": time.time(),
                "summary": summary,
                "models": models,
                "data": records,
                "total": total,
                "limit": limit,
                "offset": offset,
            },
        )

    def _dashboard_detail(self, request_id: str) -> None:
        record = self.logbook.get(request_id)
        if record is None:
            return self._error(404, f"Unknown request `{request_id}`.", code="not_found")
        self._send_json(200, {"object": "request", "data": record})

    def _dashboard_limits(self) -> None:
        backend = self.antigravity
        if backend is None:
            return self._send_json(
                200, {"object": "limits", "available": False, "mode": self._mode(), "groups": []}
            )
        try:
            limits = backend.limits()
        except AntigravityError as exc:
            return self._send_json(
                200,
                {
                    "object": "limits",
                    "available": False,
                    "mode": self._mode(),
                    "groups": [],
                    "error": {"message": str(exc), "code": exc.code or "upstream_error"},
                },
            )
        self._send_json(200, {**limits, "available": True, "mode": self._mode()})

    def _new_record(
        self,
        body: dict,
        *,
        mode: str,
        stream: bool,
        model: str | None = None,
        effort: str | None = None,
    ) -> dict:
        system, user, prompt = request_texts(body)
        return {
            "id": "req_" + uuid.uuid4().hex[:24],
            "time": time.time(),
            "mode": mode,
            "model": model or str(body.get("model") or ""),
            "requested_model": str(body.get("model") or ""),
            "effort": effort or str(body.get("reasoning_effort") or "medium"),
            "status": "ok",
            "stream": stream,
            "interrupted": False,
            "latency_ms": 0,
            "messages": sum(1 for item in body.get("messages") or [] if isinstance(item, dict)),
            "tools": len(body.get("tools") or []) if isinstance(body.get("tools"), list) else 0,
            "usage": {},
            "request": {"system": system, "user": user, "prompt": prompt},
            "response": {"text": "", "reasoning": "", "tool_calls": []},
            "error": None,
        }

    def _save_record(self, record: dict, started: float) -> None:
        record["latency_ms"] = int((time.perf_counter() - started) * 1000)
        try:
            self.logbook.add(record)
        except Exception as exc:  # a broken journal must not break the reply
            sys.stderr.write(f"openai-proxy: could not journal request: {exc}\n")

    def _limit_headers(self, spec: ModelSpec, request_id: str, started: float) -> dict[str, str]:
        snap = self.state.snapshot(spec)
        return {
            "x-request-id": request_id,
            "openai-model": spec.id,
            "openai-organization": MOCK_ORG,
            "openai-version": OPENAI_VERSION,
            "openai-processing-ms": str(int((time.perf_counter() - started) * 1000)),
            "x-ratelimit-limit-requests": str(int(snap["limit_requests"])),
            "x-ratelimit-remaining-requests": str(int(snap["remaining_requests"])),
            "x-ratelimit-reset-requests": fmt_duration(snap["reset_requests_in"]),
            "x-ratelimit-limit-tokens": str(int(snap["limit_tokens"])),
            "x-ratelimit-remaining-tokens": str(int(snap["remaining_tokens"])),
            "x-ratelimit-reset-tokens": fmt_duration(snap["reset_tokens_in"]),
        }

    def _rate_limit_error(
        self, spec: ModelSpec, reason: str, requested: int, started: float, request_id: str
    ) -> None:
        snap = self.state.snapshot(spec)
        retry_in = snap["reset_tokens_in"] if reason == "tokens" else snap["reset_requests_in"]
        if reason == "tokens":
            message = (
                f"Rate limit reached for {spec.id} in organization {MOCK_ORG} on tokens per min (TPM): "
                f"Limit {int(snap['limit_tokens'])}, Used {int(snap['limit_tokens'])}, "
                f"Requested {requested}. Please try again in {fmt_duration(retry_in)}."
            )
        else:
            message = (
                f"Rate limit reached for {spec.id} in organization {MOCK_ORG} on requests per min (RPM): "
                f"Limit {int(snap['limit_requests'])}, Used {int(snap['limit_requests'])}, "
                f"Requested {requested}. Please try again in {fmt_duration(retry_in)}."
            )
        headers = self._limit_headers(spec, request_id, started)
        headers["retry-after"] = str(max(1, math.ceil(retry_in)))
        self._error(
            429,
            message,
            type_="rate_limit_error",
            code="rate_limit_exceeded",
            headers=headers,
        )

    # -- routes --

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/dashboard", "/dashboard/"):
            return self._serve_dashboard()
        if path == "/healthz":
            return self._send_json(200, {"status": "ok", "mode": self._mode(), "version": VERSION})
        if self.state.config.upstream and path.startswith("/v1"):
            return self._proxy(None)
        if not self._authorized():
            return
        if path == "/dashboard/api/overview":
            return self._dashboard_overview()
        if path == "/dashboard/api/limits":
            return self._dashboard_limits()
        if path.startswith("/dashboard/api/requests/"):
            return self._dashboard_detail(path[len("/dashboard/api/requests/") :])
        backend = self.antigravity
        if backend is not None:
            if path == "/v1/limits":
                return self._antigravity_limits(backend)
            if path == "/v1/models":
                return self._antigravity_models(backend)
            if path.startswith("/v1/models/"):
                return self._antigravity_model(backend, path[len("/v1/models/") :])
        if path == "/v1/models":
            data = [
                {
                    "id": spec.id,
                    "object": "model",
                    "created": spec.created,
                    "owned_by": spec.owned_by,
                }
                for spec in MODELS
            ]
            return self._send_json(200, {"object": "list", "data": data})
        if path.startswith("/v1/models/"):
            model_id = path[len("/v1/models/") :]
            spec = MODELS_BY_ID.get(model_id)
            if spec is None:
                return self._error(
                    404,
                    f"The model `{model_id}` does not exist or you do not have access to it.",
                    code="model_not_found",
                    param="model",
                )
            return self._send_json(
                200,
                {
                    "id": spec.id,
                    "object": "model",
                    "created": spec.created,
                    "owned_by": spec.owned_by,
                },
            )
        if path == "/mock/limits":
            return self._send_json(
                200,
                {
                    "mode": self._mode(),
                    "requests_served": self.state.requests_total,
                    "models": {spec.id: self.state.snapshot(spec) for spec in MODELS},
                    "upstream": self.state.upstream_limits,
                },
            )
        self._error(404, f"Unknown request URL: GET {self.path}", code="unknown_url")

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if self.state.config.upstream and path.startswith("/v1"):
            return self._proxy(self._read_body())
        if not self._authorized():
            return
        backend = self.antigravity
        if backend is not None and path == "/v1/chat/completions":
            return self._antigravity_chat(backend)
        if path != "/v1/chat/completions":
            return self._error(404, f"Unknown request URL: POST {self.path}", code="unknown_url")
        started = time.perf_counter()
        request_id = "req_" + uuid.uuid4().hex[:24]
        self._handle_chat(started, request_id)

    # -- antigravity --

    def _antigravity_limits(self, backend: "AntigravityBackend") -> None:
        try:
            limits = backend.limits()
        except AntigravityError as exc:
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        self._send_json(200, limits)

    def _antigravity_models(self, backend: "AntigravityBackend") -> None:
        try:
            models = backend.listing()
        except AntigravityError as exc:
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        data = [
            {
                "id": model.id,
                "object": "model",
                "created": 0,
                "owned_by": "antigravity",
                "display_name": model.display_name,
            }
            for model in models
        ]
        self._send_json(200, {"object": "list", "data": data})

    def _antigravity_model(self, backend: "AntigravityBackend", model_id: str) -> None:
        try:
            models = backend.listing()
        except AntigravityError as exc:
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        # Suffixed IDs (`gemini-4-hydrogen-high`) also resolve: the catalog
        # exposes one entry per model and effort is picked via reasoning_effort.
        wanted = base_model_id(model_id)
        for model in models:
            if model.id == wanted:
                return self._send_json(
                    200,
                    {
                        "id": model.id,
                        "object": "model",
                        "created": 0,
                        "owned_by": "antigravity",
                        "display_name": model.display_name,
                    },
                )
        self._error(
            404,
            f"The model `{model_id}` does not exist or you do not have access to it.",
            code="model_not_found",
            param="model",
        )

    def _antigravity_chat(self, backend: "AntigravityBackend") -> None:
        raw = self._read_body()
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as exc:
            return self._error(
                400, f"We could not parse the JSON body of your request: {exc.msg}.", code="invalid_json"
            )
        if not isinstance(body, dict):
            return self._error(400, "Request body must be a JSON object.", code="invalid_json")

        request_id = "req_" + uuid.uuid4().hex[:24]
        if body.get("stream"):
            return self._antigravity_stream(backend, body, request_id)

        started = time.perf_counter()
        record = self._new_record(
            body,
            mode="antigravity",
            stream=False,
            effort=str(body.get("reasoning_effort") or "medium"),
        )
        try:
            payload = backend.complete(body)
        except AntigravityError as exc:
            record["status"] = "error"
            record["error"] = {
                "message": str(exc),
                "code": exc.code or "upstream_error",
                "status": exc.status,
            }
            self._save_record(record, started)
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        message = payload["choices"][0]["message"]
        record["model"] = str(payload.get("model") or record["model"])
        record["usage"] = usage_summary(payload.get("usage"))
        record["response"] = {
            "text": str(message.get("content") or ""),
            "reasoning": str(message.get("reasoning_content") or ""),
            "tool_calls": [
                {
                    "name": (call.get("function") or {}).get("name"),
                    "arguments": (call.get("function") or {}).get("arguments"),
                }
                for call in message.get("tool_calls") or []
                if isinstance(call, dict)
            ],
        }
        self._save_record(record, started)
        headers = {
            "x-request-id": request_id,
            "openai-model": str(payload.get("model") or body.get("model") or ""),
            "openai-organization": MOCK_ORG,
            "openai-processing-ms": str(int((time.perf_counter() - started) * 1000)),
        }
        self._send_json(200, payload, headers)

    def _antigravity_stream(self, backend: "AntigravityBackend", body: dict, request_id: str) -> None:
        include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
        tool_index = 0
        started = time.perf_counter()
        record = self._new_record(
            body,
            mode="antigravity",
            stream=True,
            effort=str(body.get("reasoning_effort") or "medium"),
        )
        try:
            model = backend.resolve(body)
        except AntigravityError as exc:
            record["status"] = "error"
            record["error"] = {
                "message": str(exc),
                "code": exc.code or "upstream_error",
                "status": exc.status,
            }
            self._save_record(record, started)
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        record["model"] = model
        chunk_id = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        base = {"id": chunk_id, "object": "chat.completion.chunk", "created": created, "model": model}
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[dict] = []
        usage: dict | None = None
        status = "ok"

        def emit(payload: dict) -> None:
            self._write_chunk(b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("x-request-id", request_id)
        self.send_header("openai-model", model)
        self.end_headers()

        try:
            emit(
                {
                    **base,
                    "choices": [
                        {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}
                    ],
                }
            )
            for event in backend.stream(body):
                if "reasoning" in event:
                    reasoning_parts.append(str(event["reasoning"]))
                    emit(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"reasoning_content": event["reasoning"]},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                if "text" in event:
                    text_parts.append(str(event["text"]))
                    emit(
                        {
                            **base,
                            "choices": [
                                {"index": 0, "delta": {"content": event["text"]}, "finish_reason": None}
                            ],
                        }
                    )
                if "tool_calls" in event:
                    deltas = []
                    for call in event["tool_calls"]:
                        tool_calls.append(
                            {
                                "name": (call.get("function") or {}).get("name"),
                                "arguments": (call.get("function") or {}).get("arguments"),
                            }
                        )
                        deltas.append(
                            {
                                "index": tool_index,
                                "id": call["id"],
                                "type": "function",
                                "function": call["function"],
                            }
                        )
                        tool_index += 1
                    emit(
                        {
                            **base,
                            "choices": [
                                {"index": 0, "delta": {"tool_calls": deltas}, "finish_reason": None}
                            ],
                        }
                    )
                if "finish" in event:
                    usage = event.get("usage") or usage
                    emit(
                        {
                            **base,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": event["finish"]}],
                        }
                    )
                    if include_usage and event.get("usage"):
                        emit({**base, "choices": [], "usage": event["usage"]})
            self._write_chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            status = "aborted"
            record["interrupted"] = True
            return
        except AntigravityError as exc:
            status = "error"
            record["error"] = {
                "message": str(exc),
                "code": exc.code or "upstream_error",
                "status": exc.status,
            }
            payload = {
                "error": {
                    "message": str(exc),
                    "type": "api_error",
                    "param": None,
                    "code": exc.code or "upstream_error",
                }
            }
            try:
                self._write_chunk(b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n")
                self._write_chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            record["status"] = status
            record["usage"] = usage_summary(usage)
            record["response"] = {
                "text": "".join(text_parts),
                "reasoning": "".join(reasoning_parts),
                "tool_calls": tool_calls,
            }
            self._save_record(record, started)

    # -- chat completions --

    def _handle_chat(self, started: float, request_id: str) -> None:
        raw = self._read_body()
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as exc:
            return self._error(
                400, f"We could not parse the JSON body of your request: {exc.msg}.", code="invalid_json"
            )
        if not isinstance(body, dict):
            return self._error(400, "Request body must be a JSON object.", code="invalid_json")

        model_id = body.get("model")
        if not isinstance(model_id, str) or not model_id:
            return self._error(
                400, "you must provide a model parameter", code="missing_required_parameter", param="model"
            )
        spec = MODELS_BY_ID.get(model_id)
        if spec is None:
            return self._error(
                404,
                f"The model `{model_id}` does not exist or you do not have access to it.",
                code="model_not_found",
                param="model",
            )

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            return self._error(
                400, "'messages' must be a non-empty array.", code="invalid_value", param="messages"
            )

        if (body.get("n") or 1) != 1:
            return self._error(
                400, "'n' other than 1 is not supported by this server.", code="unsupported_value", param="n"
            )

        effort = body.get("reasoning_effort") or "medium"
        if effort not in spec.efforts:
            supported = ", ".join(f"'{value}'" for value in spec.efforts)
            return self._error(
                400,
                f"Unsupported value: '{effort}' is not supported with the '{spec.id}' model. "
                f"Supported values are: {supported}.",
                code="unsupported_value",
                param="reasoning_effort",
            )

        max_tokens = body.get("max_completion_tokens")
        if max_tokens is None:
            max_tokens = body.get("max_tokens")
        if max_tokens is None:
            max_tokens = 4096
        if not isinstance(max_tokens, int) or max_tokens <= 0:
            return self._error(
                400,
                "'max_completion_tokens' must be a positive integer.",
                code="invalid_value",
                param="max_completion_tokens",
            )

        prompt_tokens = prompt_tokens_for(messages, body.get("tools"))
        if prompt_tokens > spec.context:
            return self._error(
                400,
                f"This model's maximum context length is {spec.context} tokens. "
                f"However, your messages resulted in {prompt_tokens} tokens.",
                code="context_length_exceeded",
                param="messages",
            )

        admitted, reason = self.state.admit(spec, prompt_tokens)
        if not admitted:
            requested = prompt_tokens if reason == "tokens" else 1
            return self._rate_limit_error(spec, reason, requested, started, request_id)

        reply = build_reply(spec, effort, messages)
        reasoning_tokens = min(REASONING_TOKENS.get(effort, 0), max_tokens)
        text_tokens = estimate_tokens(reply)
        completion_tokens = min(max_tokens, text_tokens + reasoning_tokens)
        reasoning_reported = min(reasoning_tokens, max(0, completion_tokens - text_tokens))
        self.state.charge_tokens(spec, completion_tokens)
        with self.state.lock:
            self.state.requests_total += 1

        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "completion_tokens_details": {"reasoning_tokens": reasoning_reported},
        }
        completion_id = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        headers = self._limit_headers(spec, request_id, started)
        record = self._new_record(
            body, mode="mock", stream=bool(body.get("stream")), model=spec.id, effort=effort
        )
        record["usage"] = usage_summary(usage)
        record["response"] = {"text": reply, "reasoning": "", "tool_calls": []}

        if body.get("stream"):
            return self._stream_chat(
                spec, body, completion_id, created, reply, usage, headers, record, started
            )

        self._save_record(record, started)
        payload = {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": spec.id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply, "refusal": None},
                    "finish_reason": "stop",
                    "logprobs": None,
                }
            ],
            "usage": usage,
            "system_fingerprint": SYSTEM_FINGERPRINT,
        }
        self._send_json(200, payload, headers)

    def _stream_chat(
        self,
        spec: ModelSpec,
        body: dict,
        completion_id: str,
        created: int,
        reply: str,
        usage: dict,
        headers: dict[str, str],
        record: dict,
        started: float,
    ) -> None:
        include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
        base = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": spec.id,
            "system_fingerprint": SYSTEM_FINGERPRINT,
        }

        def emit(payload: dict) -> None:
            self._write_chunk(
                b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"
            )

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()

        try:
            emit(
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": ""},
                            "finish_reason": None,
                            "logprobs": None,
                        }
                    ],
                }
            )
            for piece in split_words(reply):
                emit(
                    {
                        **base,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": piece},
                                "finish_reason": None,
                                "logprobs": None,
                            }
                        ],
                    }
                )
                if self.state.config.chunk_delay:
                    time.sleep(self.state.config.chunk_delay)
            emit(
                {
                    **base,
                    "choices": [
                        {"index": 0, "delta": {}, "finish_reason": "stop", "logprobs": None}
                    ],
                }
            )
            if include_usage:
                emit({**base, "choices": [], "usage": usage})
            self._write_chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            record["status"] = "aborted"
            record["interrupted"] = True
        self._save_record(record, started)

    # -- upstream proxy --

    def _proxy(self, body: bytes | None) -> None:
        config = self.state.config
        target = urlparse(config.upstream or "")
        connection_class = (
            http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        )
        path = target.path.rstrip("/") + self.path

        headers = {
            "Host": target.netloc,
            "Accept": self.headers.get("accept", "*/*"),
            "User-Agent": self.headers.get("user-agent", f"openai-proxy/{VERSION}"),
        }
        if body:
            headers["Content-Type"] = self.headers.get("content-type", "application/json")
        if config.upstream_key:
            headers["Authorization"] = f"Bearer {config.upstream_key}"
        elif self.headers.get("authorization"):
            headers["Authorization"] = self.headers["authorization"]
        for name in ("openai-beta", "openai-organization", "openai-project"):
            value = self.headers.get(name)
            if value:
                headers[name] = value

        try:
            connection = connection_class(target.netloc, timeout=120)
            connection.request(self.command, path, body=body or None, headers=headers)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            return self._error(
                502,
                f"Could not reach upstream {config.upstream}: {exc}",
                type_="api_connection_error",
            )

        rate_headers = {
            name.lower(): value
            for name, value in response.getheaders()
            if name.lower().startswith("x-ratelimit-")
        }
        if rate_headers:
            with self.state.lock:
                self.state.upstream_limits[self.path] = rate_headers

        skip = {
            "content-length",
            "transfer-encoding",
            "connection",
            "keep-alive",
            "content-encoding",
            "server",
            "date",
        }
        passthrough = [
            (name, value) for name, value in response.getheaders() if name.lower() not in skip
        ]
        content_type = response.getheader("content-type") or ""

        if "text/event-stream" in content_type:
            self.send_response(response.status)
            for name, value in passthrough:
                self.send_header(name, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                while True:
                    data = response.read(4096)
                    if not data:
                        break
                    self._write_chunk(data)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            data = response.read()
            self.send_response(response.status)
            for name, value in passthrough:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except BrokenPipeError:
                pass

        connection.close()


def make_server(host: str, port: int, config: Config) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.state = State(config)  # type: ignore[attr-defined]
    server.log = RequestLog(config.log_file)  # type: ignore[attr-defined]
    if config.antigravity_client is not None:
        server.antigravity = AntigravityBackend(  # type: ignore[attr-defined]
            config.antigravity_client, cli_models=config.cli_models
        )
    elif config.antigravity:
        server.antigravity = AntigravityBackend(  # type: ignore[attr-defined]
            build_antigravity_client(config), cli_models=config.cli_models
        )
    else:
        server.antigravity = None  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="openai_proxy", description="Local OpenAI-compatible proxy and Antigravity bridge."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--api-key", default=None, help="require this key in Authorization: Bearer")
    parser.add_argument(
        "--upstream",
        default=None,
        help="base URL of a real OpenAI-compatible provider, e.g. https://api.openai.com",
    )
    parser.add_argument(
        "--upstream-key", default=None, help="upstream API key (defaults to $OPENAI_API_KEY)"
    )
    parser.add_argument("--rpm-scale", type=float, default=1.0, help="RPM limit multiplier")
    parser.add_argument("--tpm-scale", type=float, default=1.0, help="TPM limit multiplier")
    parser.add_argument("--chunk-delay", type=float, default=0.0, help="delay between SSE chunks, sec")
    parser.add_argument(
        "--antigravity",
        action="store_true",
        help="enable Antigravity mode (Cloud Code Assist) using token from keyring",
    )
    parser.add_argument(
        "--antigravity-base",
        default=None,
        help=f"Cloud Code Assist base URL (default {BASE_URL})",
    )
    parser.add_argument("--project", default=None, help="GCP project ID (resolved via loadCodeAssist by default)")
    parser.add_argument(
        "--token-file",
        default=None,
        help="load OAuth token JSON from file instead of keyring",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help=(
            "append the dashboard request journal here "
            "(default: $XDG_STATE_HOME/openai-proxy/requests.jsonl)"
        ),
    )
    parser.add_argument(
        "--no-log", action="store_true", help="keep the request journal in memory only"
    )
    args = parser.parse_args(argv)

    config = Config(
        api_key=args.api_key or os.environ.get("OPENAI_PROXY_KEY"),
        upstream=args.upstream or os.environ.get("OPENAI_UPSTREAM"),
        upstream_key=args.upstream_key or os.environ.get("OPENAI_API_KEY"),
        rpm_scale=args.rpm_scale,
        tpm_scale=args.tpm_scale,
        chunk_delay=args.chunk_delay,
        antigravity=args.antigravity,
        antigravity_base=args.antigravity_base,
        project=args.project,
        token_file=args.token_file,
        log_file=None
        if args.no_log
        else (args.log_file or os.environ.get("OPENAI_PROXY_LOG") or default_log_path()),
        # In live mode, `/v1/models` is merged with the CLI's own model list.
        cli_models=load_cli_models if args.antigravity else None,
    )
    server = make_server(args.host, args.port, config)
    host, port = server.server_address[:2]
    if config.antigravity:
        mode = f"antigravity -> {config.antigravity_base or BASE_URL}"
    elif config.upstream:
        mode = f"proxy -> {config.upstream}"
    else:
        mode = "mock"
    print(f"openai-proxy {VERSION} on http://{host}:{port} ({mode})", file=sys.stderr)
    print(f"dashboard: http://{host}:{port}/", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("openai-proxy: stopped", file=sys.stderr)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""OpenAI-compatible server: a local drop-in provider.

Implements `/v1/models` and `/v1/chat/completions` with usage,
`x-ratelimit-*` headers, SSE streaming, and `reasoning_effort`.
Mock by default. Select --antigravity or --upstream explicitly for live use.

    python3 -m openai_proxy.server --port 8787
    python3 -m openai_proxy.server --upstream https://api.openai.com \\
        --upstream-key "$OPENAI_API_KEY"
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
from collections import deque
from itertools import chain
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

try:  # module run: python3 -m openai_proxy.server
    from . import anthropic_api, responses_api
except ImportError:  # script run: python3 openai_proxy/server.py
    import anthropic_api  # type: ignore[no-redef]
    import responses_api  # type: ignore[no-redef]

VERSION = "0.1.0"
WINDOW_SECONDS = 60.0
MOCK_ORG = "org-mock"
OPENAI_VERSION = "2020-10-01"
SYSTEM_FINGERPRINT = "fp_mock_0001"
MAX_BODY_BYTES = 10 * 1024 * 1024

# HTTP status -> Anthropic error `type` for `/v1/messages`.
ANTHROPIC_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    502: "api_error",
    503: "overloaded_error",
    529: "overloaded_error",
}


class RequestError(Exception):
    """A request the mock mode itself rejects, rendered in each route's shape."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 400,
        code: str = "invalid_request_error",
        param: str | None = None,
        type_: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.param = param
        self.type_ = type_
        self.headers = headers


def default_log_path() -> str:
    """Journal location unless --log-file or $OPENAI_PROXY_LOG overrides it."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "openai-proxy", "requests.jsonl")


DASHBOARD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
DASHBOARD_ASSETS = {
    "/dashboard/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard/dashboard.js": ("dashboard.js", "text/javascript"),
}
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
# The levels are Antigravity's, not OpenAI's: the bridge appends one of them to
# the model ID (`claude-opus-5-5-high`), so the mock accepts the same set.
REASONING_TOKENS = {"low": 128, "medium": 512, "high": 2048, "xhigh": 4096, "max": 8192}
EFFORTS = tuple(REASONING_TOKENS)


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
    owned_by: str = "antigravity"


# The IDs are the ones Antigravity serves, without the effort suffix the bridge
# appends; sizes and rate limits are placeholders, like the rest of mock mode.
MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("claude-opus-5-5", 1754870400, 400_000, EFFORTS, 500, 500_000, owned_by="anthropic"),
    ModelSpec("claude-sonnet-5-5", 1754870400, 400_000, EFFORTS, 1_000, 2_000_000, owned_by="anthropic"),
    ModelSpec("gemini-4-neon", 1754870400, 400_000, EFFORTS, 1_000, 2_000_000, owned_by="google"),
    ModelSpec("gemini-4-hydrogen", 1754870400, 400_000, EFFORTS, 2_000, 4_000_000, owned_by="google"),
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
    log_content: bool = False
    text_tools: bool = False
    max_concurrent: int = 4
    max_rpm: int = 30


class LiveBudget:
    """Shared rolling request budget for all live POST routes, including SSE."""

    def __init__(self, config: Config) -> None:
        self.slots = threading.BoundedSemaphore(config.max_concurrent)
        self.maximum = config.max_rpm
        self.starts: deque[float] = deque()
        self.lock = threading.Lock()

    def acquire(self) -> int:
        with self.lock:
            now = time.monotonic()
            while self.starts and self.starts[0] <= now - 60:
                self.starts.popleft()
            if len(self.starts) >= self.maximum:
                return max(1, math.ceil(self.starts[0] + 60 - now))
            if not self.slots.acquire(blocking=False):
                return 1
            self.starts.append(now)
            return 0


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


def _rate_limit_failure(spec: ModelSpec, state: State, reason: str, requested: int) -> RequestError:
    """Mock-mode 429 with the same counters the chat route reports."""
    snap = state.snapshot(spec)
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
    headers = {
        "retry-after": str(max(1, math.ceil(retry_in))),
        "x-ratelimit-limit-requests": str(int(snap["limit_requests"])),
        "x-ratelimit-remaining-requests": str(int(snap["remaining_requests"])),
        "x-ratelimit-reset-requests": fmt_duration(snap["reset_requests_in"]),
        "x-ratelimit-limit-tokens": str(int(snap["limit_tokens"])),
        "x-ratelimit-remaining-tokens": str(int(snap["remaining_tokens"])),
        "x-ratelimit-reset-tokens": fmt_duration(snap["reset_tokens_in"]),
    }
    return RequestError(
        message,
        status=429,
        code="rate_limit_exceeded",
        type_="rate_limit_error",
        headers=headers,
    )


def mock_completion(body: dict, state: State) -> dict:
    """Deterministic local reply; the single mock implementation for all routes."""
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise RequestError(
            "you must provide a model parameter", code="missing_required_parameter", param="model"
        )
    spec = MODELS_BY_ID.get(model)
    if spec is None:
        raise RequestError(
            f"The model `{model}` does not exist or you do not have access to it.",
            status=404,
            code="model_not_found",
            param="model",
        )

    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise RequestError("'messages' must be a non-empty array.", code="invalid_value", param="messages")
    if (body.get("n") or 1) != 1:
        raise RequestError(
            "'n' other than 1 is not supported by this server.",
            code="unsupported_value",
            param="n",
        )

    effort = body.get("reasoning_effort") or "medium"
    if effort not in spec.efforts:
        supported = ", ".join(f"'{value}'" for value in spec.efforts)
        raise RequestError(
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
        raise RequestError(
            "'max_completion_tokens' must be a positive integer.",
            code="invalid_value",
            param="max_completion_tokens",
        )

    prompt_tokens = prompt_tokens_for(messages, body.get("tools"))
    if prompt_tokens > spec.context:
        raise RequestError(
            f"This model's maximum context length is {spec.context} tokens. "
            f"However, your messages resulted in {prompt_tokens} tokens.",
            code="context_length_exceeded",
            param="messages",
        )

    admitted, reason = state.admit(spec, prompt_tokens)
    if not admitted:
        raise _rate_limit_failure(spec, state, reason, prompt_tokens)

    reply = build_reply(spec, effort, messages)
    reasoning_tokens = min(REASONING_TOKENS.get(effort, 0), max_tokens)
    text_tokens = estimate_tokens(reply)
    completion_tokens = min(max_tokens, text_tokens + reasoning_tokens)
    reasoning_reported = min(reasoning_tokens, max(0, completion_tokens - text_tokens))
    state.charge_tokens(spec, completion_tokens)
    with state.lock:
        state.requests_total += 1

    usage = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "completion_tokens_details": {"reasoning_tokens": reasoning_reported},
    }
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:24],
        "object": "chat.completion",
        "created": int(time.time()),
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


def mock_events(payload: dict, delay: float = 0.0) -> Iterator[dict]:
    """Turn a mock completion into the event stream a backend yields."""
    choice = (payload.get("choices") or [{}])[0]
    text = str((choice.get("message") or {}).get("content") or "")
    for piece in split_words(text):
        yield {"text": piece}
        if delay:
            time.sleep(delay)
    yield {"finish": "stop", "usage": payload.get("usage")}


def tap_events(events: Iterator[dict], acc: dict[str, Any]) -> Iterator[dict]:
    """Pass backend events through while collecting the journal's parts."""
    for event in events:
        if event.get("reasoning"):
            acc["reasoning"].append(str(event["reasoning"]))
        if event.get("text"):
            acc["text"].append(str(event["text"]))
        for call in event.get("tool_calls") or []:
            function = call.get("function") or {}
            acc["tool_calls"].append(
                {"name": function.get("name"), "arguments": function.get("arguments")}
            )
        if event.get("usage"):
            acc["usage"] = event["usage"]
        yield event


class AntigravityBackend:
    """Translates OpenAI requests into v1internal and back."""

    MODEL_TTL_SECONDS = 300.0
    # `agy usage` spawns the CLI and makes a network request, so cache it briefly.
    LIMITS_TTL_SECONDS = 60.0

    def __init__(self, client: AntigravityClient, cli_models: Any = None, *, text_tools: bool = False) -> None:
        self.client = client
        self.text_tools = text_tools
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
            except AntigravityError as exc:
                if (not self._models or (exc.status or 502) < 500
                        or time.monotonic() - self._models_at >= 2 * self.MODEL_TTL_SECONDS):
                    raise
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
        calls = checked_tool_calls(body, payload)
        if not calls and self.text_tools:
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

    def start_stream(self, body: dict) -> tuple[str, Iterator[dict]]:
        # Obtain the first upstream result before committing to HTTP 200.
        model = self.resolve(body)
        events = self.stream(body, model)
        return model, chain((next(events),), events)

    def stream(self, body: dict, model: str) -> Iterator[dict]:
        finish = "stop"
        usage: dict | None = None
        calls_seen = False
        # Hold text until stream end when tools are declared so a text-formatted
        # tool call can still be converted into native tool_calls.
        buffering = self.text_tools and bool(requested_tool_names(body))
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
            calls = checked_tool_calls(body, payload)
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


def allowed_tools(body: dict) -> set[str]:
    names = requested_tool_names(body)
    choice = body.get("tool_choice")
    if isinstance(choice, dict):
        function = choice.get("function")
        selected = function.get("name") if isinstance(function, dict) else None
        names = {name for name in names if name == selected}
    elif choice not in (None, "auto", "required"):
        return set()
    return names


def checked_tool_calls(body: dict, payload: dict) -> list[dict]:
    calls = extract_tool_calls(payload)
    if calls:
        allowed = allowed_tools(body)
        if any(call['name'] not in allowed for call in calls):
            raise AntigravityError('Provider returned a disallowed tool', status=502)
    return calls


def fallback_tool_calls(body: dict, text: str) -> tuple[list[dict], str]:
    names = allowed_tools(body)
    if not text or not names or isinstance(body.get("response_format"), dict):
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
    timeout = 30

    def end_headers(self) -> None:
        if self.close_connection:
            self.send_header('Connection', 'close')
        super().end_headers()

    @property
    def state(self) -> State:
        return self.server.state  # type: ignore[attr-defined]

    @property
    def logbook(self) -> RequestLog:
        return self.server.log  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Search terms and other query parameters may contain private text.
        if format.startswith('"%s"') and args:
            args = (str(args[0]).split('?', 1)[0], *args[1:])
        super().log_message(format, *args)

    # -- responses --

    def _send_json(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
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
        if status == 429:
            type_ = 'rate_limit_error'
        payload = {"error": {"message": message, "type": type_, "param": param, "code": code}}
        self._send_json(status, payload, headers)

    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(b"%X\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    # -- helpers --

    def _authorized(self) -> bool:
        api_key = self.state.config.api_key
        if not api_key:
            return True
        header = self.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        # Anthropic clients authenticate with `x-api-key` instead of a bearer token.
        if token == api_key or (self.headers.get("x-api-key") or "").strip() == api_key:
            return True
        shown = f"sk-...{token[-4:]}" if len(token) > 8 else "(none)"
        message = f"Incorrect API key provided: {shown}."
        if self.path.split("?", 1)[0].startswith("/v1/messages"):
            # Anthropic clients parse their own error envelope.
            self._send_json(
                401,
                {"type": "error", "error": {"type": "authentication_error", "message": message}},
            )
        else:
            self._error(401, message, code="invalid_api_key")
        return False

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            raise ConnectionError('Incomplete POST body')
        return data

    def _json_body(self) -> dict | None:
        """Read and parse the request body, answering in the OpenAI error shape."""
        raw = self._read_body()
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            self._error(
                400,
                "We could not parse the JSON body of your request.",
                code="invalid_json",
            )
            return None
        if not isinstance(body, dict):
            self._error(400, "Request body must be a JSON object.", code="invalid_json")
            return None
        return body

    def _mode(self) -> str:
        if self.state.config.antigravity:
            return "antigravity"
        return "proxy" if self.state.config.upstream else "mock"

    @property
    def antigravity(self) -> "AntigravityBackend | None":
        return getattr(self.server, "antigravity", None)

    # -- dashboard --

    def _serve_dashboard(self, path: str) -> None:
        if path in DASHBOARD_ASSETS:
            filename, content_type = DASHBOARD_ASSETS[path]
            try:
                with open(os.path.join(os.path.dirname(DASHBOARD_PATH), filename), "rb") as asset:
                    body = asset.read()
            except OSError:
                self.send_error(404)
                return
        else:
            body = dashboard_page()
            content_type = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'",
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

    # -- routes --

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/dashboard", "/dashboard/") or path in DASHBOARD_ASSETS:
            return self._serve_dashboard(path)
        if path == "/healthz":
            return self._send_json(200, {"status": "ok", "mode": self._mode(), "version": VERSION})
        if not self._authorized():
            return
        if self.state.config.upstream and path.startswith("/v1/"):
            return self._proxy(None)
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
        self.close_connection = True  # Never reuse a connection with unread POST bytes.
        if self.headers.get('Origin') and not self.state.config.api_key:
            return self._error(403, 'Browser POST requests require a configured proxy key.')
        if not self._authorized():
            return
        lengths = self.headers.get_all('Content-Length', [])
        if (self.headers.get('Transfer-Encoding') is not None or len(lengths) > 1
                or (lengths and not re.fullmatch(r'[0-9]{1,19}', lengths[0]))):
            return self._error(400, 'Invalid request framing.', code='invalid_request')
        if lengths and int(lengths[0]) > MAX_BODY_BYTES:
            return self._error(413, 'Request body too large.', code='request_too_large')
        upstream = self.state.config.upstream and path.startswith('/v1/')
        live = upstream or (self.antigravity is not None and path in (
            '/v1/chat/completions', '/v1/messages', '/v1/responses'))
        if not live:
            return self._dispatch_post(path)
        budget = self.server.budget
        retry = budget.acquire()
        if retry:
            headers = {'Retry-After': str(retry)}
            message = 'Local live request budget exceeded.'
            if path == '/v1/messages':
                return self._send_json(429, {'type': 'error', 'error': {
                    'type': 'rate_limit_error', 'message': message}}, headers)
            return self._error(429, message, type_='rate_limit_error',
                               code='rate_limit_exceeded', headers=headers)
        try:
            if upstream:
                return self._proxy(self._read_body())
            return self._dispatch_post(path)
        finally:
            budget.slots.release()

    def _dispatch_post(self, path: str) -> None:
        backend = self.antigravity
        if path == "/v1/messages":
            return self._messages()
        if path == "/v1/messages/count_tokens":
            return self._count_tokens()
        if path == "/v1/responses":
            return self._responses()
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
        body = self._json_body()
        if body is None:
            return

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
            model, events = backend.start_stream(body)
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
            for event in events:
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

    # -- anthropic messages and openai responses --

    def _chat_payload(self, chat: dict) -> dict:
        """Answer a chat.completions body with whichever backend is active."""
        backend = self.antigravity
        if backend is not None:
            return backend.complete(chat)
        return mock_completion(chat, self.state)

    def _chat_events(self, chat: dict) -> Iterator[dict]:
        """Stream a chat.completions body; validation runs before the SSE headers."""
        backend = self.antigravity
        if backend is not None:
            return backend.start_stream(chat)[1]
        return mock_events(mock_completion(chat, self.state), self.state.config.chunk_delay)

    def _write_event(self, name: str, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        self._write_chunk(b"event: " + name.encode() + b"\ndata: " + data + b"\n\n")

    def _journal_error(self, record: dict, exc: Exception, started: float) -> None:
        record["status"] = "error"
        record["error"] = {
            "message": str(exc),
            "code": getattr(exc, "code", None) or "upstream_error",
            "status": getattr(exc, "status", None),
        }
        self._save_record(record, started)

    def _send_protocol_error(self, exc: Exception, *, protocol: str) -> None:
        status = getattr(exc, "status", None) or 502
        headers = getattr(exc, "headers", None)
        if protocol == "anthropic":
            kind = ANTHROPIC_ERROR_TYPES.get(status, "api_error")
            return self._send_json(
                status, {"type": "error", "error": {"type": kind, "message": str(exc)}}, headers
            )
        self._error(
            status,
            str(exc),
            type_=getattr(exc, "type_", None)
            or ("api_error" if status >= 500 else "invalid_request_error"),
            code=getattr(exc, "code", None) or "upstream_error",
            param=getattr(exc, "param", None),
            headers=headers,
        )

    def _messages(self) -> None:
        started = time.perf_counter()
        request_id = "req_" + uuid.uuid4().hex[:24]
        body = self._json_body()
        if body is None:
            return
        chat = anthropic_api.to_chat_request(body)
        streaming = bool(body.get("stream"))
        record = self._new_record(chat, mode=self._mode(), stream=streaming)
        if streaming:
            return self._messages_stream(chat, body, record, started, request_id)

        try:
            payload = self._chat_payload(chat)
        except (RequestError, AntigravityError) as exc:
            self._journal_error(record, exc, started)
            return self._send_protocol_error(exc, protocol="anthropic")

        message = anthropic_api.message_from_chat(
            payload,
            model=str(chat.get("model") or ""),
            thinking=anthropic_api.thinking_enabled(body),
        )
        record["model"] = message["model"]
        record["usage"] = usage_summary(payload.get("usage"))
        record["response"] = {
            "text": "".join(
                str(block.get("text") or "")
                for block in message["content"]
                if block["type"] == "text"
            ),
            "reasoning": "".join(
                str(block.get("thinking") or "")
                for block in message["content"]
                if block["type"] == "thinking"
            ),
            "tool_calls": [
                {"name": block.get("name"), "arguments": json.dumps(block.get("input"), ensure_ascii=False)}
                for block in message["content"]
                if block["type"] == "tool_use"
            ],
        }
        self._save_record(record, started)
        self._send_json(200, message, {"x-request-id": request_id})

    def _messages_stream(
        self, chat: dict, body: dict, record: dict, started: float, request_id: str
    ) -> None:
        try:
            events = self._chat_events(chat)
        except (RequestError, AntigravityError) as exc:
            self._journal_error(record, exc, started)
            return self._send_protocol_error(exc, protocol="anthropic")

        message_id = "msg_" + uuid.uuid4().hex[:24]
        model = str(chat.get("model") or "")
        input_tokens = prompt_tokens_for(chat.get("messages") or [], chat.get("tools"))
        acc: dict[str, Any] = {"text": [], "reasoning": [], "tool_calls": [], "usage": None}
        self._open_sse(request_id)

        status = "ok"
        try:
            for name, payload in anthropic_api.stream_events(
                tap_events(events, acc),
                model=model,
                message_id=message_id,
                input_tokens=input_tokens,
                thinking=anthropic_api.thinking_enabled(body),
            ):
                self._write_event(name, payload)
            self._close_sse()
        except (BrokenPipeError, ConnectionResetError):
            status = "aborted"
            record["interrupted"] = True
        except (RequestError, AntigravityError) as exc:
            status = "error"
            record["error"] = {
                "message": str(exc),
                "code": getattr(exc, "code", None) or "upstream_error",
                "status": getattr(exc, "status", None),
            }
            kind = ANTHROPIC_ERROR_TYPES.get(getattr(exc, "status", None) or 502, "api_error")
            try:
                self._write_event(
                    "error", {"type": "error", "error": {"type": kind, "message": str(exc)}}
                )
                self._close_sse()
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            record["status"] = status
            record["usage"] = usage_summary(acc["usage"])
            record["response"] = {
                "text": "".join(acc["text"]),
                "reasoning": "".join(acc["reasoning"]),
                "tool_calls": acc["tool_calls"],
            }
            self._save_record(record, started)

    def _count_tokens(self) -> None:
        body = self._json_body()
        if body is None:
            return
        chat = anthropic_api.to_chat_request(body)
        tokens = prompt_tokens_for(chat.get("messages") or [], chat.get("tools"))
        self._send_json(200, {"input_tokens": tokens})

    def _responses(self) -> None:
        started = time.perf_counter()
        request_id = "req_" + uuid.uuid4().hex[:24]
        body = self._json_body()
        if body is None:
            return
        chat = responses_api.to_chat_request(body)
        streaming = bool(body.get("stream"))
        record = self._new_record(chat, mode=self._mode(), stream=streaming)
        if streaming:
            return self._responses_stream(chat, body, record, started, request_id)

        try:
            payload = self._chat_payload(chat)
        except (RequestError, AntigravityError) as exc:
            self._journal_error(record, exc, started)
            return self._send_protocol_error(exc, protocol="responses")

        response = responses_api.response_from_chat(
            payload, body, model=str(chat.get("model") or "")
        )
        record["model"] = response["model"]
        record["usage"] = usage_summary(payload.get("usage"))
        record["response"] = {
            "text": "".join(
                str(part.get("text") or "")
                for item in response["output"]
                if item["type"] == "message"
                for part in item["content"]
            ),
            "reasoning": "",
            "tool_calls": [
                {"name": item["name"], "arguments": item["arguments"]}
                for item in response["output"]
                if item["type"] == "function_call"
            ],
        }
        self._save_record(record, started)
        self._send_json(200, response, {"x-request-id": request_id})

    def _responses_stream(
        self, chat: dict, body: dict, record: dict, started: float, request_id: str
    ) -> None:
        try:
            events = self._chat_events(chat)
        except (RequestError, AntigravityError) as exc:
            self._journal_error(record, exc, started)
            return self._send_protocol_error(exc, protocol="responses")

        model = str(chat.get("model") or "")
        acc: dict[str, Any] = {"text": [], "reasoning": [], "tool_calls": [], "usage": None}
        self._open_sse(request_id)

        status = "ok"
        try:
            for name, payload in responses_api.stream_events(
                tap_events(events, acc), body=body, model=model
            ):
                self._write_event(name, payload)
            self._close_sse()
        except (BrokenPipeError, ConnectionResetError):
            status = "aborted"
            record["interrupted"] = True
        except (RequestError, AntigravityError) as exc:
            status = "error"
            record["error"] = {
                "message": str(exc),
                "code": getattr(exc, "code", None) or "upstream_error",
                "status": getattr(exc, "status", None),
            }
            try:
                failed = responses_api.failed_response(
                    body,
                    model,
                    {"code": getattr(exc, "code", None) or "api_error", "message": str(exc)},
                )
                self._write_event("response.failed", {"type": "response.failed", "response": failed})
                self._close_sse()
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            record["status"] = status
            record["usage"] = usage_summary(acc["usage"])
            record["response"] = {
                "text": "".join(acc["text"]),
                "reasoning": "".join(acc["reasoning"]),
                "tool_calls": acc["tool_calls"],
            }
            self._save_record(record, started)

    def _open_sse(self, request_id: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("x-request-id", request_id)
        self.end_headers()

    def _close_sse(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    # -- chat completions --

    def _handle_chat(self, started: float, request_id: str) -> None:
        body = self._json_body()
        if body is None:
            return
        try:
            payload = mock_completion(body, self.state)
        except RequestError as exc:
            return self._error(
                exc.status,
                str(exc),
                type_=exc.type_ or "invalid_request_error",
                code=exc.code,
                param=exc.param,
                headers=exc.headers,
            )

        spec = MODELS_BY_ID[str(payload["model"])]
        usage = payload["usage"]
        reply = str((payload["choices"][0]["message"].get("content")) or "")
        headers = self._limit_headers(spec, request_id, started)
        record = self._new_record(
            body,
            mode="mock",
            stream=bool(body.get("stream")),
            model=spec.id,
            effort=str(body.get("reasoning_effort") or "medium"),
        )
        record["usage"] = usage_summary(usage)
        record["response"] = {"text": reply, "reasoning": "", "tool_calls": []}

        if body.get("stream"):
            return self._stream_chat(
                spec,
                body,
                str(payload["id"]),
                int(payload["created"]),
                reply,
                usage,
                headers,
                record,
                started,
            )

        self._save_record(record, started)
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
        elif not config.api_key and self.headers.get("authorization"):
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
    if config.upstream and (config.antigravity or config.antigravity_client is not None):
        raise ValueError('Choose exactly one live provider')
    if config.max_rpm < 1 or config.max_concurrent < 1:
        raise ValueError('Live request limits must be positive')
    if not (config.api_key or '').strip():
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host == 'localhost'
        if not local:
            raise ValueError('Set OPENAI_PROXY_KEY before binding outside loopback')
    server = ThreadingHTTPServer((host, port), Handler)
    server.budget = LiveBudget(config)
    server.daemon_threads = True
    server.state = State(config)  # type: ignore[attr-defined]
    server.log = RequestLog(config.log_file, include_content=config.log_content)  # type: ignore[attr-defined]
    if config.antigravity_client is not None:
        server.antigravity = AntigravityBackend(  # type: ignore[attr-defined]
            config.antigravity_client, cli_models=config.cli_models, text_tools=config.text_tools
        )
    elif config.antigravity:
        server.antigravity = AntigravityBackend(  # type: ignore[attr-defined]
            build_antigravity_client(config), cli_models=config.cli_models, text_tools=config.text_tools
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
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
    modes.add_argument(
        "--mock",
        action="store_true",
        help="mock mode: deterministic replies, no live calls",
    )
    modes.add_argument(
        "--antigravity",
        action="store_true",
        help="Explicit live bridge (risk of Antigravity suspension)",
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
    parser.add_argument('--log-content', action='store_true', help='Include sensitive prompts and responses in the journal')
    parser.add_argument('--text-tools', action='store_true', help='Allow text examples to become tool calls (unsafe)')
    parser.add_argument('--max-concurrent', type=int, default=4)
    parser.add_argument('--max-rpm', type=int, default=30)
    args = parser.parse_args(argv)
    antigravity = args.antigravity
    if args.upstream is not None:
        target = urlparse(args.upstream)
        if target.scheme not in ('https', 'http') or not target.hostname or target.username is not None:
            parser.error('Expected an HTTP(S) upstream without embedded credentials')
    if antigravity:
        print('Warning: unofficial bridge; Antigravity access may be suspended. https://antigravity.google/docs/faq/', file=sys.stderr)
    config = Config(
        api_key=args.api_key or os.environ.get("OPENAI_PROXY_KEY"),
        upstream=args.upstream,
        log_content=args.log_content,
        text_tools=args.text_tools,
        max_concurrent=args.max_concurrent,
        max_rpm=args.max_rpm,
        upstream_key=args.upstream_key or os.environ.get("OPENAI_API_KEY"),
        rpm_scale=args.rpm_scale,
        tpm_scale=args.tpm_scale,
        chunk_delay=args.chunk_delay,
        antigravity=antigravity,
        antigravity_base=args.antigravity_base,
        project=args.project,
        token_file=args.token_file,
        log_file=None
        if args.no_log
        else (args.log_file or os.environ.get("OPENAI_PROXY_LOG") or default_log_path()),
        # The provider catalog, not the installed CLI, determines account access.
    )
    try:
        server = make_server(args.host, args.port, config)
    except ValueError as exc:
        parser.error(str(exc))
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

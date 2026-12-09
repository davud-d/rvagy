"""OpenAI-совместимый сервер: локальная замена провайдеру.

Отвечает на /v1/models и /v1/chat/completions так же, как настоящий API:
usage, заголовки x-ratelimit-*, SSE-стриминг, reasoning_effort.
По умолчанию всё считает сам (mock); с --upstream пересылает запросы
настоящему провайдеру и запоминает его лимиты.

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
from urllib.parse import urlparse

try:  # обычный запуск: python3 -m openai_proxy.server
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
except ImportError:  # запуск файлом: python3 openai_proxy/server.py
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

VERSION = "0.1.0"
WINDOW_SECONDS = 60.0
MOCK_ORG = "org-mock"
OPENAI_VERSION = "2020-10-01"
SYSTEM_FINGERPRINT = "fp_mock_0001"
MAX_BODY_BYTES = 10 * 1024 * 1024

# Сколько "reasoning"-токенов показывать в usage на каждом уровне effort.
REASONING_TOKENS = {"minimal": 0, "low": 128, "medium": 512, "high": 2048}


# --- каталог моделей -------------------------------------------------------


@dataclass(frozen=True)
class ModelSpec:
    """Модель, её контекст, допустимые уровни effort и лимиты в минуту."""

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


# --- состояние и лимиты ----------------------------------------------------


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
    # Чем дополнять живой каталог моделей. None — только `fetchAvailableModels`.
    cli_models: Any = None


class Window:
    """Скользящее окно в минуту: лимит запросов или токенов."""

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
    """Общее состояние сервера: окна лимитов и последние лимиты upstream."""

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
        """Проверить лимиты до ответа: сначала запрос, потом промпт-токены."""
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


# --- токены и текст --------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Грубая оценка без токенизатора: примерно 4 символа на токен."""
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
    """Переводит OpenAI-запросы в v1internal и обратно."""

    MODEL_TTL_SECONDS = 300.0
    # `agy usage` — это отдельный запуск CLI и сетевой запрос, поэтому квоту
    # подержим недолго общей: чаще минуты смотреть её смысла нет.
    LIMITS_TTL_SECONDS = 60.0

    def __init__(self, client: AntigravityClient, cli_models: Any = None) -> None:
        self.client = client
        # Серверный каталог не содержит моделей, которые аккаунту выключили,
        # а CLI их всё равно предлагает (`gemini-4-neon-*` и т.п.), поэтому
        # /v1/models склеивает оба списка. None — CLI не трогаем.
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
                    raise  # первый запрос не удался — честной ошибки достаточно
                return self._models
            extra = self._cli_models() if self._cli_models is not None else []
            self._models = merge_models(live, extra)
            self._models_at = time.monotonic()
            return self._models

    def limits(self) -> dict:
        """Квота аккаунта: группы моделей, в каждой окна 5h и weekly."""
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
        """Каталог для /v1/models: без уровней, их задаёт reasoning_effort."""
        return collapse_models(self.models())

    def resolve(self, body: dict) -> str:
        """id модели с уровнем мышления из `reasoning_effort`."""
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
        # С tools текст придерживается до конца потока: иначе текстовый вызов
        # нельзя перевести в нативный, не отдав клиенту уже отправленный JSON.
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
    """Проверки OpenAI-запроса, которые мост не умеет обойти молча."""
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise AntigravityError(
            "you must provide a model parameter",
            status=400,
            code="missing_required_parameter",
        )
    if (body.get("n") or 1) != 1:
        raise AntigravityError("'n' other than 1 не поддержан", status=400, code="unsupported_value")
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise AntigravityError("'tools' must be an array", status=400, code="invalid_value")
        for tool in tools:
            if not isinstance(tool, dict) or tool.get("type") != "function":
                raise AntigravityError(
                    "переводятся только tools типа 'function'", status=400, code="unsupported_value"
                )
            function = tool.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if not isinstance(name, str) or not name:
                raise AntigravityError(
                    "у каждого tool должно быть function.name", status=400, code="invalid_value"
                )
    return model


TOOL_CALL_BUFFER_CHARS = 2000


def fallback_tool_calls(body: dict, text: str) -> tuple[list[dict], str]:
    """Если модель написала вызов текстом — переводим его в нативные tool_calls."""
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

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write("%s %s\n" % (self.address_string(), format % args))

    # -- ответы --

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

    # -- служебное --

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

    # -- маршруты --

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self._send_json(200, {"status": "ok", "mode": self._mode(), "version": VERSION})
        if self.state.config.upstream and path.startswith("/v1"):
            return self._proxy(None)
        if not self._authorized():
            return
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
        # id с уровнем (`gemini-4-hydrogen-high`) тоже отвечает: в каталоге
        # модель одна, уровень выбирается через reasoning_effort.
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
        try:
            payload = backend.complete(body)
        except AntigravityError as exc:
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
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
        try:
            model = backend.resolve(body)
        except AntigravityError as exc:
            return self._error(exc.status or 502, str(exc), code=exc.code or "upstream_error")
        chunk_id = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        base = {"id": chunk_id, "object": "chat.completion.chunk", "created": created, "model": model}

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
            return
        except AntigravityError as exc:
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

        if body.get("stream"):
            return self._stream_chat(spec, body, completion_id, created, reply, usage, headers)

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
            pass

    # -- прокси в настоящий upstream --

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
        prog="openai_proxy", description="Локальный OpenAI-совместимый сервер."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--api-key", default=None, help="требовать этот ключ в Authorization: Bearer")
    parser.add_argument(
        "--upstream",
        default=None,
        help="базовый URL настоящего провайдера, например https://api.openai.com",
    )
    parser.add_argument(
        "--upstream-key", default=None, help="ключ для upstream (по умолчанию $OPENAI_API_KEY)"
    )
    parser.add_argument("--rpm-scale", type=float, default=1.0, help="множитель лимита запросов в минуту")
    parser.add_argument("--tpm-scale", type=float, default=1.0, help="множитель лимита токенов в минуту")
    parser.add_argument("--chunk-delay", type=float, default=0.0, help="пауза между чанками SSE, сек")
    parser.add_argument(
        "--antigravity",
        action="store_true",
        help="ходить в Antigravity (Cloud Code Assist); токен берётся из keyring",
    )
    parser.add_argument(
        "--antigravity-base",
        default=None,
        help=f"базовый URL Cloud Code Assist (по умолчанию {BASE_URL})",
    )
    parser.add_argument("--project", default=None, help="GCP-проект; по умолчанию из loadCodeAssist")
    parser.add_argument(
        "--token-file",
        default=None,
        help="взять OAuth-токен из JSON-файла вместо keyring",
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
        # В живом режиме /v1/models дополняется списком самого CLI.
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
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("openai-proxy: остановлен", file=sys.stderr)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

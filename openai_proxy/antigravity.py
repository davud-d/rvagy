"""Мост к Antigravity (Cloud Code Assist API).

Токен берётся из той же записи keyring, которой пользуется `agy`
(`service=gemini`, `username=antigravity`), поэтому отдельный логин не нужен.
Значение токена нигде не печатается и не пишется на диск.

Протокол — внутренний `v1internal`:

    POST /v1internal:loadCodeAssist          -> проект и тир
    POST /v1internal:fetchAvailableModels    -> каталог моделей
    POST /v1internal:generateContent         -> ответ целиком
    POST /v1internal:streamGenerateContent?alt=sse -> поток SSE

Запрос оборачивается в {"model": ..., "project": ..., "request": {...}},
где `request` — обычный GenerateContentRequest.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Sequence

BASE_URL = "https://daily-cloudcode-pa.googleapis.com"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

# client_id, найденные в строках /usr/bin/agy; для installed-app flow
# (PKCE) секрет не обязателен, поэтому шлём только client_id.
OAUTH_CLIENT_IDS: tuple[str, ...] = (
    "884354919052-36trc1jjb3tguiac32ov6cod268c5blh.apps.googleusercontent.com",
    "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com",
    "1098991175725-mdu1oe5cbbe1ckggsebobh94toiap657.apps.googleusercontent.com",
)

KEYRING_SERVICE = "gemini"
KEYRING_USER = "antigravity"
REFRESH_LEEWAY_SECONDS = 120

def display_name_for(model_id: str) -> str:
    return model_id


FINISH_REASONS = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
    "PROHIBITED_CONTENT": "content_filter",
    "OTHER": "stop",
}


class AntigravityError(RuntimeError):
    """Ошибка моста. `status` — HTTP-код upstream, если он был."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# --- токен -----------------------------------------------------------------


@dataclass(frozen=True)
class Credentials:
    access_token: str
    refresh_token: str | None = None
    expiry: datetime | None = None

    def expires_within(self, seconds: int = REFRESH_LEEWAY_SECONDS) -> bool:
        if self.expiry is None:
            return False
        expiry = self.expiry if self.expiry.tzinfo else self.expiry.replace(tzinfo=timezone.utc)
        return expiry - timedelta(seconds=seconds) <= datetime.now(timezone.utc)


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def parse_stored(raw: bytes | str) -> Credentials:
    """Разбирает секрет keyring: {"token": {...}, "auth_method": ...}."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AntigravityError("сохранённый токен — не JSON") from exc
    token = data.get("token", data) if isinstance(data, dict) else data
    if isinstance(token, str):
        try:
            token = json.loads(token)
        except json.JSONDecodeError as exc:
            raise AntigravityError("вложенный токен — не JSON") from exc
    if not isinstance(token, dict):
        raise AntigravityError("неизвестный формат сохранённого токена")
    access = token.get("access_token")
    if not isinstance(access, str) or not access:
        raise AntigravityError("в сохранённом токене нет access_token")
    return Credentials(
        access_token=access,
        refresh_token=token.get("refresh_token") or None,
        expiry=_parse_time(token.get("expiry") or token.get("expiry_time")),
    )


def _secret_env() -> dict[str, str]:
    """Собирает окружение для secret-tool, если шина не проброшена."""
    env = dict(os.environ)
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        uid = os.getuid()
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    return env


def load_from_keyring(timeout: float = 15.0) -> Credentials:
    command = ["secret-tool", "lookup", "service", KEYRING_SERVICE, "username", KEYRING_USER]
    try:
        proc = subprocess.run(
            command, capture_output=True, timeout=timeout, env=_secret_env(), check=False
        )
    except FileNotFoundError as exc:
        raise AntigravityError("нет `secret-tool` (пакет libsecret)") from exc
    except subprocess.TimeoutExpired as exc:
        raise AntigravityError("keyring не ответил за отведённое время") from exc
    if proc.returncode != 0 or not proc.stdout.strip():
        raise AntigravityError("в keyring нет записи Antigravity — один раз войди через `agy`")
    return parse_stored(proc.stdout)


def load_credentials(token_file: str | None = None) -> Credentials:
    """keyring, затем $AGY_TOKEN, либо явный JSON-файл."""
    if token_file:
        with open(os.path.expanduser(token_file), "rb") as handle:
            return parse_stored(handle.read())
    raw = os.environ.get("AGY_TOKEN")
    if raw:
        return parse_stored(raw)
    return load_from_keyring()


class TokenProvider:
    """Отдаёт access_token и обновляет его по refresh_token."""

    def __init__(
        self,
        loader: Callable[[], Credentials] = load_credentials,
        *,
        oauth_url: str = OAUTH_TOKEN_URL,
        client_ids: Sequence[str] = OAUTH_CLIENT_IDS,
        timeout: float = 30.0,
    ) -> None:
        self._loader = loader
        self._oauth_url = oauth_url
        self._client_ids = tuple(client_ids)
        self._timeout = timeout
        self._credentials: Credentials | None = None

    def credentials(self) -> Credentials:
        if self._credentials is None:
            self._credentials = self._loader()
        return self._credentials

    def invalidate(self) -> None:
        """Сбросить кэш: следующий вызов перечитает keyring."""
        self._credentials = None

    def token(self) -> str:
        creds = self.credentials()
        if creds.expires_within():
            self._credentials = self.refresh(creds)
            creds = self._credentials
        return creds.access_token

    def refresh(self, creds: Credentials) -> Credentials:
        if not creds.refresh_token:
            raise AntigravityError("токен истёк, refresh_token нет — запусти `agy`", status=401)
        last_error: Exception | None = None
        for client_id in self._client_ids:
            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": creds.refresh_token,
                    "client_id": client_id,
                }
            ).encode()
            request = urllib.request.Request(
                self._oauth_url,
                data=body,
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    payload = json.loads(response.read())
            except urllib.error.HTTPError as exc:
                last_error = exc
                continue
            except OSError as exc:
                raise AntigravityError(f"oauth недоступен: {exc}") from exc
            expires_in = payload.get("expires_in")
            expiry = (
                datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
                if isinstance(expires_in, (int, float))
                else None
            )
            return Credentials(
                access_token=payload["access_token"],
                refresh_token=payload.get("refresh_token") or creds.refresh_token,
                expiry=expiry,
            )
        raise AntigravityError("не удалось обновить токен", status=401) from last_error


# --- каталог моделей -------------------------------------------------------


@dataclass(frozen=True)
class ModelInfo:
    id: str
    display_name: str
    context_window: int | None = None


def display_name_for(model_id: str) -> str:
    return model_id


def parse_models(data: dict) -> list[ModelInfo]:
    raw = data.get("models") or data.get("availableModels") or {}
    entries: list[tuple[str, dict]] = []
    if isinstance(raw, dict):
        entries = [(str(key), meta if isinstance(meta, dict) else {}) for key, meta in raw.items()]
    elif isinstance(raw, list):
        for meta in raw:
            if not isinstance(meta, dict):
                continue
            model_id = meta.get("id") or meta.get("name") or meta.get("model")
            if model_id:
                entries.append((str(model_id), meta))
    models: list[ModelInfo] = []
    for model_id, meta in entries:
        display = meta.get("displayName") or meta.get("display_name") or display_name_for(model_id)
        context = meta.get("maxTokens") or meta.get("contextWindow") or meta.get("context_window")
        models.append(
            ModelInfo(
                id=model_id,
                display_name=str(display),
                context_window=int(context) if isinstance(context, (int, float)) else None,
            )
        )
    return models


def starter_models() -> list[ModelInfo]:
    return [ModelInfo(id=model_id, display_name=display_name_for(model_id)) for model_id in STARTER_MODEL_IDS]


# --- перевод OpenAI -> Gemini ---------------------------------------------


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") in {"text", "input_text"}:
                parts.append(str(part.get("text", "")))
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def to_gemini_request(body: dict) -> dict:
    """OpenAI chat.completions -> GenerateContentRequest."""
    contents: list[dict] = []
    system: list[str] = []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        text = content_text(message.get("content"))
        if role == "system":
            if text:
                system.append(text)
            continue
        if not text:
            continue
        contents.append({"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]})
    if not contents:
        raise AntigravityError("'messages' не содержат ни одного сообщения", status=400, code="invalid_value")

    request: dict[str, Any] = {"contents": contents}
    if system:
        request["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}

    generation: dict[str, Any] = {}
    for source, target in (("temperature", "temperature"), ("top_p", "topP")):
        value = body.get(source)
        if isinstance(value, (int, float)):
            generation[target] = value
    max_tokens = body.get("max_completion_tokens") or body.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        generation["maxOutputTokens"] = max_tokens
    stop = body.get("stop")
    if isinstance(stop, str) and stop:
        generation["stopSequences"] = [stop]
    elif isinstance(stop, list):
        stops = [item for item in stop if isinstance(item, str) and item]
        if stops:
            generation["stopSequences"] = stops
    response_format = body.get("response_format")
    if isinstance(response_format, dict):
        kind = response_format.get("type")
        if kind in {"json_object", "json_schema"}:
            generation["responseMimeType"] = "application/json"
        schema = (response_format.get("json_schema") or {}).get("schema")
        if kind == "json_schema" and isinstance(schema, dict):
            generation["responseSchema"] = schema
    if generation:
        request["generationConfig"] = generation
    return request


def response_text(payload: dict) -> tuple[str, str]:
    """(текст, reasoning) из GenerateContentResponse."""
    text: list[str] = []
    reasoning: list[str] = []
    for candidate in payload.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        parts = (candidate.get("content") or {}).get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            piece = part.get("text")
            if not isinstance(piece, str):
                continue
            (reasoning if part.get("thought") else text).append(piece)
    return "".join(text), "".join(reasoning)


def candidate_finish(payload: dict) -> str | None:
    for candidate in payload.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        reason = candidate.get("finishReason")
        if reason:
            return FINISH_REASONS.get(str(reason), "stop")
    return None


def usage_from(payload: dict) -> dict | None:
    meta = payload.get("usageMetadata")
    if not isinstance(meta, dict):
        return None
    prompt = int(meta.get("promptTokenCount") or 0)
    thoughts = int(meta.get("thoughtsTokenCount") or 0)
    completion = int(meta.get("candidatesTokenCount") or 0) + thoughts
    total = int(meta.get("totalTokenCount") or (prompt + completion))
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }
    if thoughts:
        usage["completion_tokens_details"] = {"reasoning_tokens": thoughts}
    return usage


# --- клиент ----------------------------------------------------------------


class AntigravityClient:
    """Тонкий клиент v1internal: модели, ответ, поток."""

    def __init__(
        self,
        tokens: TokenProvider | Any,
        *,
        base: str = BASE_URL,
        project: str | None = None,
        timeout: float = 180.0,
    ) -> None:
        self.tokens = tokens
        self.base = base.rstrip("/")
        self.project = project
        self.timeout = timeout
        self._project_resolved = project is not None

    # -- служебное --

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.tokens.token()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def _payload(payload: dict) -> bytes:
        return json.dumps(payload, ensure_ascii=False).encode()

    @staticmethod
    def _message(body: bytes) -> str:
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return body.decode("utf-8", "replace")[:300]
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            return str(error.get("message") or error.get("status") or "")
        return json.dumps(data, ensure_ascii=False)[:300]

    def _request(self, path: str, payload: dict) -> urllib.request.Request:
        return urllib.request.Request(
            self.base + path, data=self._payload(payload), method="POST", headers=self._headers()
        )

    def _post(self, path: str, payload: dict) -> tuple[int, bytes]:
        for attempt in range(2):
            try:
                with urllib.request.urlopen(self._request(path, payload), timeout=self.timeout) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                body = exc.read()
                if exc.code == 401 and attempt == 0:
                    self.tokens.invalidate()
                    continue
                return exc.code, body
            except OSError as exc:
                raise AntigravityError(f"upstream недоступен: {exc}", status=502) from exc
        raise AntigravityError("upstream дважды ответил 401", status=401)

    def _open(self, path: str, payload: dict):
        for attempt in range(2):
            try:
                return urllib.request.urlopen(self._request(path, payload), timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                body = exc.read()
                if exc.code == 401 and attempt == 0:
                    self.tokens.invalidate()
                    continue
                raise AntigravityError(
                    self._message(body) or f"HTTP {exc.code}", status=exc.code
                ) from exc
            except OSError as exc:
                raise AntigravityError(f"upstream недоступен: {exc}", status=502) from exc
        raise AntigravityError("upstream дважды ответил 401", status=401)

    def _scoped(self, payload: dict) -> dict:
        self.ensure_project()
        if self.project and "project" not in payload:
            payload = {**payload, "project": self.project}
        return payload

    # -- api --

    def ensure_project(self) -> str | None:
        if self._project_resolved:
            return self.project
        self._project_resolved = True
        try:
            status, body = self._post(
                "/v1internal:loadCodeAssist", {"metadata": {"pluginType": "GEMINI_CLI"}}
            )
        except AntigravityError:
            return None
        if status != 200:
            return None
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return None
        project = data.get("cloudaicompanionProject") or data.get("cloudCodeProject")
        if isinstance(project, str) and project:
            self.project = project
        return self.project

    def models(self) -> list[ModelInfo]:
        status, body = self._post("/v1internal:fetchAvailableModels", self._scoped({}))
        if status != 200:
            raise AntigravityError(self._message(body) or f"HTTP {status}", status=status)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise AntigravityError("каталог моделей — не JSON", status=502) from exc
        models = parse_models(data)
        if not models:
            raise AntigravityError("upstream вернул пустой каталог моделей", status=502)
        return models

    def generate(self, model: str, request: dict) -> dict:
        payload = self._scoped({"model": model, "request": request})
        status, body = self._post("/v1internal:generateContent", payload)
        if status != 200:
            raise AntigravityError(self._message(body) or f"HTTP {status}", status=status)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise AntigravityError("ответ upstream — не JSON", status=502) from exc
        return data.get("response", data)

    def stream(self, model: str, request: dict) -> Iterator[dict]:
        payload = self._scoped({"model": model, "request": request})
        response = self._open("/v1internal:streamGenerateContent?alt=sse", payload)
        try:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                yield event.get("response", event) if isinstance(event, dict) else {}
        finally:
            response.close()

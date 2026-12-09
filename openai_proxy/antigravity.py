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

import base64
import binascii
import functools
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Sequence

BASE_URL = "https://daily-cloudcode-pa.googleapis.com"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

# Сервер различает клиентов по User-Agent. Голое `antigravity-client` он
# принимает только для `claude-*`, а на `gemini-4-*` отвечает 404 «Requested
# entity was not found»; User-Agent самого CLI (`antigravity/cli/<версия>`)
# проходит для всех моделей. Версию берём у установленного `agy` — на
# неподдерживаемую версию сервер отвечает отказом, — иначе из константы.
USER_AGENT_FALLBACK_VERSION = "1.5.25"


@functools.lru_cache(maxsize=1)
def cli_version(timeout: float = 20.0) -> str | None:
    """Версия установленного `agy`; None, если его нет или он не ответил."""
    try:
        proc = subprocess.run(
            ["agy", "--version"], capture_output=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    match = re.search(r"\d+(?:\.\d+)+", proc.stdout.decode("utf-8", "replace"))
    return match.group(0) if match else None


def user_agent() -> str:
    """User-Agent в формате CLI, под которым сервер отдаёт модели."""
    return f"antigravity/cli/{cli_version() or USER_AGENT_FALLBACK_VERSION}"


# Каким клиентом представляться в loadCodeAssist.
CLIENT_METADATA = {"ideType": "ANTIGRAVITY", "pluginType": "GEMINI"}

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
        # Google требует client_secret, которого в бинаре для этих client_id
        # нет. Зато сам CLI обновляет токен штатно и кладёт его в keyring,
        # поэтому просим это сделать его и перечитываем запись.
        via_cli = self._refresh_via_cli()
        if via_cli is not None:
            return via_cli
        raise AntigravityError("не удалось обновить токен", status=401) from last_error

    def _refresh_via_cli(self, timeout: float = 120.0) -> Credentials | None:
        """Запускает `agy models` — он обновляет токен в keyring — и перечитывает его."""
        try:
            subprocess.run(
                ["agy", "models"], capture_output=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        try:
            fresh = self._loader()
        except AntigravityError:
            return None
        return None if fresh.expires_within() else fresh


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


# --- уровень мышления в id модели -----------------------------------------

# Уровень зашит в id: `claude-opus-5-5-high`, `gemini-4-neon-xhigh`. Клиент
# выбирает модель без суффикса, а уровень берётся из `reasoning_effort`
# (по умолчанию `medium`), поэтому в /v1/models одна запись на модель, а не
# запись на каждый уровень.
EFFORT_SUFFIXES: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
_LEVEL_IN_NAME = re.compile(
    r"\s*\(\s*(?:low|medium|high|xhigh|max|extra high|thinking|minimal)\s*\)\s*$", re.I
)


def split_effort_suffix(model_id: str) -> tuple[str, str | None]:
    """`claude-opus-5-5-high` -> (`claude-opus-5-5`, `high`); иначе (id, None)."""
    base, _, suffix = model_id.rpartition("-")
    if base and suffix in EFFORT_SUFFIXES:
        return base, suffix
    return model_id, None


def base_model_id(model_id: str) -> str:
    """id модели без уровня мышления."""
    return split_effort_suffix(model_id)[0]


def effort_suffix(effort: Any) -> str:
    """`reasoning_effort` -> суффикс id; неизвестный уровень считается medium."""
    if isinstance(effort, str) and effort in EFFORT_SUFFIXES:
        return effort
    return DEFAULT_EFFORT


def resolve_model_id(model: str, effort: Any, available: Sequence[str]) -> str:
    """Подставляет уровень мышления в id модели.

    Точный id из каталога (клиент сам прислал `-high`) не трогаем. Иначе берём
    `-<effort>`, при его отсутствии у аккаунта — `-medium`, затем любой
    доступный уровень этой модели: набор уровней у аккаунтов разный.
    Неизвестную модель возвращаем как есть, 404 решает вызывающий.
    """
    known = set(available)
    base, suffix = split_effort_suffix(model)
    if suffix and model in known:
        return model
    variants = [item for item in known if base_model_id(item) == base]
    if not variants:
        return model
    wanted = f"{base}-{suffix or effort_suffix(effort)}"
    if wanted in known:
        return wanted
    for level in (DEFAULT_EFFORT, *EFFORT_SUFFIXES):
        candidate = f"{base}-{level}"
        if candidate in known:
            return candidate
    return sorted(variants)[0]


def collapse_models(models: Sequence[ModelInfo]) -> list[ModelInfo]:
    """Каталог без уровней: один пункт на модель, уровень задаёт effort."""
    collapsed: dict[str, ModelInfo] = {}
    for model in models:
        base = base_model_id(model.id)
        if base in collapsed:
            continue
        name = _LEVEL_IN_NAME.sub("", model.display_name).strip() or base
        collapsed[base] = ModelInfo(id=base, display_name=name, context_window=model.context_window)
    return list(collapsed.values())


# --- каталог, который показывает сам CLI ------------------------------------

# Серверный `fetchAvailableModels` отдаёт только те модели, что включены
# аккаунту: у аккаунта бывают выключены целые семейства (`gemini-4-neon-*`,
# `gemini-4-carbon-*`), хотя CLI их всё равно предлагает. `agy models` —
# собственный список выбора модели, поэтому /v1/models склеивает оба источника.
# Модели не выдумываются: только то, что реально пришло от сервера или CLI.


def parse_cli_models(text: str) -> list[ModelInfo]:
    """Вывод `agy models` (`id<TAB>display`) -> каталог."""
    models: list[ModelInfo] = []
    for line in text.splitlines():
        model_id, tab, name = line.partition("\t")
        model_id = model_id.strip()
        if not tab or not model_id or " " in model_id:
            continue
        models.append(ModelInfo(id=model_id, display_name=name.strip() or model_id))
    return models


def load_cli_models(timeout: float = 60.0) -> list[ModelInfo]:
    """`agy models` — список моделей, который видит сам CLI.

    Запуск может не удаться (нет `agy`, нет сети, протух токен); тогда список
    пустой, и остаётся live-каталог. Подставлять вместо него догадки незачем.
    """
    try:
        proc = subprocess.run(
            ["agy", "models"],
            capture_output=True,
            timeout=timeout,
            check=False,
            env=_secret_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return parse_cli_models(proc.stdout.decode("utf-8", "replace"))


def merge_models(primary: Sequence[ModelInfo], extra: Sequence[ModelInfo]) -> list[ModelInfo]:
    """`primary` задаёт порядок и описание, `extra` добавляет недостающие id."""
    merged = list(primary)
    seen = {model.id for model in merged}
    for model in extra:
        if model.id in seen:
            continue
        seen.add(model.id)
        merged.append(model)
    return merged


# --- квоты ------------------------------------------------------------------

# `agy usage --json` отдаёт квоту уже сгруппированной: группы моделей
# ("Gemini Models", "Claude and GPT models"), в каждой — окна с
# `remaining_fraction` и `reset_time`. Сам `v1internal:retrieveUserQuota`
# отдаёт плоские `buckets` без окон, поэтому группировку берём у CLI: она
# меняется вместе с сервером и конфигом аккаунта, а не с нами.
WINDOW_ORDER: tuple[str, ...] = ("5h", "weekly")


def _percent(fraction: float) -> float:
    return round(fraction * 100, 2)


def normalize_limits(data: dict) -> dict:
    """`agy usage --json` -> понятный ответ для /v1/limits.

    Внутри группы окна идут от короткого к длинному (`5h`, `weekly`); у каждого
    видно, сколько осталось, сколько уже израсходовано и когда обнулится.
    """
    command = data.get("command") if isinstance(data, dict) else None
    payload = command.get("data") if isinstance(command, dict) else None
    groups_raw = payload.get("groups") if isinstance(payload, dict) else None

    groups: list[dict] = []
    for group in groups_raw or []:
        if not isinstance(group, dict):
            continue
        windows: list[dict] = []
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            fraction = bucket.get("remaining_fraction")
            if not isinstance(fraction, (int, float)):
                continue  # не окно квоты (например, кредиты) — не выдумываем
            fraction = min(1.0, max(0.0, float(fraction)))
            window = str(bucket.get("window") or "")
            windows.append(
                {
                    "window": window,
                    "name": str(bucket.get("name") or ""),
                    "remaining": round(fraction, 6),
                    "remaining_percent": _percent(fraction),
                    "used_percent": _percent(1.0 - fraction),
                    "reset_at": bucket.get("reset_time"),
                    "description": str(bucket.get("description") or ""),
                }
            )
        windows.sort(
            key=lambda item: WINDOW_ORDER.index(item["window"])
            if item["window"] in WINDOW_ORDER
            else len(WINDOW_ORDER)
        )
        groups.append(
            {
                "name": str(group.get("name") or ""),
                "models": str(group.get("description") or ""),
                "windows": windows,
            }
        )

    result: dict[str, Any] = {
        "object": "limits",
        "status": str(data.get("status") or "") if isinstance(data, dict) else "",
        "groups": groups,
    }
    if isinstance(payload, dict) and isinstance(payload.get("description"), str):
        result["note"] = payload["description"]
    return result


def load_limits(timeout: float = 120.0) -> dict:
    """Квота аккаунта: `agy usage --json`, разобранный и приведённый в порядок."""
    try:
        proc = subprocess.run(
            ["agy", "usage", "--json"], capture_output=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise AntigravityError("нет `agy` — квоту взять неоткуда") from exc
    except subprocess.TimeoutExpired as exc:
        raise AntigravityError("`agy usage` не ответил за отведённое время") from exc
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise AntigravityError(message or f"`agy usage` вернул код {proc.returncode}", status=502)
    try:
        data = json.loads(proc.stdout)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AntigravityError("`agy usage --json` вернул не JSON", status=502) from exc
    if not isinstance(data, dict):
        raise AntigravityError("`agy usage --json` вернул не объект", status=502)
    status = str(data.get("status") or "").upper()
    if status not in {"", "SUCCESS"}:
        detail = str(data.get("response") or "").strip()
        raise AntigravityError(detail or f"`agy usage` статус {status}", status=502)
    return normalize_limits(data)


# --- tools: OpenAI <-> Gemini ---------------------------------------------

_SCHEMA_TYPES = {
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}


def sanitize_schema(schema: Any) -> dict:
    """JSON Schema из OpenAI -> Schema, которую принимает GenerateContent.

    Gemini знает только часть полей: `additionalProperties`, `default`,
    `$defs` и прочие ключи отбрасываются, а типы пишутся заглавными.
    """
    if not isinstance(schema, dict):
        return {"type": "OBJECT"}
    out: dict[str, Any] = {}
    kind = schema.get("type")
    nullable = False
    if isinstance(kind, list):
        nullable = any(item == "null" for item in kind)
        kinds = [item for item in kind if isinstance(item, str) and item != "null"]
        kind = kinds[0] if kinds else None
    if isinstance(kind, str) and kind in _SCHEMA_TYPES:
        out["type"] = _SCHEMA_TYPES[kind]
    elif isinstance(schema.get("properties"), dict):
        out["type"] = "OBJECT"
    if nullable:
        out["nullable"] = True
    description = schema.get("description")
    if isinstance(description, str) and description:
        out["description"] = description
    if isinstance(schema.get("format"), str):
        out["format"] = schema["format"]
    enum = schema.get("enum")
    if isinstance(enum, list):
        values = [str(item) for item in enum if isinstance(item, (str, int, float, bool))]
        if values:
            out["enum"] = values
            out.setdefault("type", "STRING")
    required = schema.get("required")
    if isinstance(required, list):
        names = [str(item) for item in required if isinstance(item, str)]
        if names:
            out["required"] = names
    properties = schema.get("properties")
    if isinstance(properties, dict):
        out["properties"] = {str(name): sanitize_schema(value) for name, value in properties.items()}
    items = schema.get("items")
    if isinstance(items, dict):
        out["items"] = sanitize_schema(items)
    variants = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(variants, list):
        cleaned = [sanitize_schema(item) for item in variants if isinstance(item, dict)]
        if cleaned:
            out["anyOf"] = cleaned
    if "type" not in out and "anyOf" not in out:
        out["type"] = "OBJECT" if "properties" in out else "STRING"
    return out


def to_gemini_function(tool: Any) -> dict | None:
    """Один OpenAI tool -> FunctionDeclaration; не-function отбрасывается."""
    if not isinstance(tool, dict) or tool.get("type") != "function":
        return None
    function = tool.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    if not isinstance(name, str) or not name:
        return None
    declaration: dict[str, Any] = {"name": name}
    description = function.get("description")
    if isinstance(description, str) and description:
        declaration["description"] = description
    declaration["parameters"] = sanitize_schema(function.get("parameters"))
    return declaration


def tool_declarations(tools: Any) -> list[dict]:
    declarations: list[dict] = []
    if not isinstance(tools, list):
        return declarations
    for tool in tools:
        declaration = to_gemini_function(tool)
        if declaration is not None:
            declarations.append(declaration)
    return declarations


def requested_tool_names(body: dict) -> set[str]:
    return {declaration["name"] for declaration in tool_declarations(body.get("tools"))}


def to_gemini_tool_config(body: dict) -> dict | None:
    """tool_choice OpenAI -> toolConfig.functionCallingConfig."""
    if not tool_declarations(body.get("tools")):
        return None
    choice = body.get("tool_choice")
    config: dict[str, Any] = {"mode": "AUTO"}
    if choice == "none":
        config["mode"] = "NONE"
    elif choice == "required":
        config["mode"] = "ANY"
    elif isinstance(choice, dict):
        function = choice.get("function")
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str) and name:
            config["mode"] = "ANY"
            config["allowedFunctionNames"] = [name]
    return {"functionCallingConfig": config}


def _encode_call_id(signature: str | None) -> str:
    """OpenAI id вызова.

    Gemini для thinking-моделей требует вернуть thoughtSignature следующего
    запроса, поэтому подпись едет внутри id: клиент возвращает id как есть.
    """
    if not signature:
        return f"call_{uuid.uuid4().hex[:24]}"
    token = base64.urlsafe_b64encode(signature.encode()).decode().rstrip("=")
    return f"call_sig_{token}.{uuid.uuid4().hex[:12]}"


def _decode_call_id(call_id: Any) -> str | None:
    prefix = "call_sig_"
    if not isinstance(call_id, str) or not call_id.startswith(prefix):
        return None
    token, _, _suffix = call_id[len(prefix) :].partition(".")
    if not token:
        return None
    padding = "=" * (-len(token) % 4)
    try:
        return base64.urlsafe_b64decode(token + padding).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _json_object(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


def _arguments_object(arguments: Any) -> dict:
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str) and arguments.strip():
        parsed = _json_object(arguments)
        if isinstance(parsed, dict):
            return parsed
        return {"input": arguments}
    return {}


def _tool_response(content: Any) -> dict:
    """Тело functionResponse: Gemini ждёт объект, а не строку."""
    text = content_text(content)
    stripped = text.strip()
    parsed = _json_object(stripped) if stripped else None
    if isinstance(parsed, dict):
        return parsed or {"output": ""}
    if parsed is not None:
        return {"output": parsed}
    return {"output": text}


def _append_parts(contents: list[dict], role: str, parts: list[dict]) -> None:
    if not parts:
        return
    if contents and contents[-1]["role"] == role:
        contents[-1]["parts"].extend(parts)
    else:
        contents.append({"role": role, "parts": parts})


def _assistant_parts(message: dict, call_names: dict[str, str]) -> list[dict]:
    parts: list[dict] = []
    text = content_text(message.get("content"))
    if text:
        parts.append({"text": text})
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        call_id = str(call.get("id") or "")
        if call_id:
            call_names[call_id] = name
        payload: dict[str, Any] = {"name": name}
        arguments = _arguments_object(function.get("arguments"))
        if arguments:
            payload["args"] = arguments
        part: dict[str, Any] = {"functionCall": payload}
        signature = _decode_call_id(call_id)
        if signature:
            part["thoughtSignature"] = signature
        parts.append(part)
    return parts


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
    """OpenAI chat.completions -> GenerateContentRequest.

    `tools` становятся `functionDeclarations`, история с `tool_calls` и
    `role: "tool"` — парами `functionCall` / `functionResponse`.
    """
    contents: list[dict] = []
    system: list[str] = []
    call_names: dict[str, str] = {}

    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            text = content_text(message.get("content"))
            if text:
                system.append(text)
            continue
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            name = call_names.get(call_id) or message.get("name") or "tool"
            _append_parts(
                contents,
                "user",
                [
                    {
                        "functionResponse": {
                            "name": str(name),
                            "response": _tool_response(message.get("content")),
                        }
                    }
                ],
            )
            continue
        if role == "assistant":
            _append_parts(contents, "model", _assistant_parts(message, call_names))
            continue
        text = content_text(message.get("content"))
        if text:
            _append_parts(contents, "user", [{"text": text}])

    if not contents:
        raise AntigravityError("'messages' не содержат ни одного сообщения", status=400, code="invalid_value")

    request: dict[str, Any] = {"contents": contents}
    if system:
        request["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}

    declarations = tool_declarations(body.get("tools"))
    if declarations:
        request["tools"] = [{"functionDeclarations": declarations}]
        tool_config = to_gemini_tool_config(body)
        if tool_config:
            request["toolConfig"] = tool_config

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
            generation["responseSchema"] = sanitize_schema(schema)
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


def extract_tool_calls(payload: dict) -> list[dict]:
    """functionCall-части ответа: [{"name", "arguments", "signature"}]."""
    calls: list[dict] = []
    for candidate in payload.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        parts = (candidate.get("content") or {}).get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            call = part.get("functionCall")
            if not isinstance(call, dict):
                continue
            name = call.get("name")
            if not isinstance(name, str) or not name:
                continue
            args = call.get("args")
            if isinstance(args, str):
                arguments = args
            elif args is None:
                arguments = "{}"
            else:
                arguments = json.dumps(args, ensure_ascii=False)
            signature = part.get("thoughtSignature")
            calls.append(
                {
                    "name": name,
                    "arguments": arguments,
                    "signature": signature if isinstance(signature, str) else None,
                }
            )
    return calls


def make_tool_call(call: dict) -> dict:
    """Внутренний вызов -> элемент tool_calls в формате OpenAI."""
    return {
        "id": _encode_call_id(call.get("signature")),
        "type": "function",
        "function": {"name": call["name"], "arguments": call["arguments"]},
    }


_TAG_PATTERN = re.compile(r"<(?P<tag>tool_use|tool_call|function_call)>(?P<body>.*?)</(?P=tag)>", re.S)
_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(?P<body>.+?)```", re.S)


def _calls_from_payload(data: Any, allowed: set[str]) -> list[dict]:
    items = data if isinstance(data, list) else [data]
    calls: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, dict):
            name = name.get("name")
        if not isinstance(name, str):
            name = item.get("tool") if isinstance(item.get("tool"), str) else None
        if not isinstance(name, str) or name not in allowed:
            continue
        arguments: Any = None
        for key in ("input", "arguments", "parameters", "args"):
            if key in item:
                arguments = item[key]
                break
        if isinstance(arguments, str):
            serialized = arguments
        elif arguments is None:
            serialized = "{}"
        else:
            serialized = json.dumps(arguments, ensure_ascii=False)
        calls.append({"name": name, "arguments": serialized, "signature": None})
    return calls


def tool_calls_from_text(text: str, allowed: set[str]) -> tuple[list[dict], str]:
    """Вызовы, написанные текстом, -> нативные tool_calls.

    Понимает `<tool_use>`/`<tool_call>`/`<function_call>`, ```json-блоки и
    ответ целиком в виде JSON. Посторонний JSON не трогается: имя функции
    должно совпасть с тем, что клиент действительно прислал в `tools`.
    """
    if not isinstance(text, str) or not text.strip() or not allowed:
        return [], text

    calls: list[dict] = []
    rest = text
    for match in _TAG_PATTERN.finditer(text):
        found = _calls_from_payload(_json_object(match.group("body").strip()), allowed)
        if found:
            calls.extend(found)
            rest = rest.replace(match.group(0), "")

    if not calls:
        for match in _FENCE_PATTERN.finditer(rest):
            found = _calls_from_payload(_json_object(match.group("body").strip()), allowed)
            if found:
                calls.extend(found)
                rest = rest.replace(match.group(0), "")

    if not calls:
        found = _calls_from_payload(_json_object(rest.strip()), allowed)
        if found:
            calls.extend(found)
            rest = ""

    if not calls:
        return [], text
    return calls, rest.strip()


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
    # Попадание в кэш промпта бэкенд сообщает только когда оно было,
    # поэтому details пишем лишь при наличии поля; 0 значит «не попало».
    if "cachedContentTokenCount" in meta:
        usage["prompt_tokens_details"] = {
            "cached_tokens": int(meta.get("cachedContentTokenCount") or 0)
        }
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
            "User-Agent": user_agent(),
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
                "/v1internal:loadCodeAssist", {"metadata": dict(CLIENT_METADATA)}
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

    def limits(self) -> dict:
        """Квота аккаунта в понятном виде (группы -> окна 5h/weekly)."""
        return load_limits()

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

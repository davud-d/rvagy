"""Journal of chat requests behind the dashboard.

The journal keeps the most recent requests in memory for the UI and, when a
path is given, appends them to a JSONL file so daily totals survive restarts.
Text is clipped to keep memory bounded; the token breakdown is computed here
so the dashboard reads one consistent shape.

Content is opt-in. Legacy content is hidden on read, not erased on disk.
`--no-log` keeps everything in memory only.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from typing import Any

MAX_TEXT_CHARS = 8_000
MAX_PROMPT_CHARS = 16_000
MAX_REASONING_CHARS = 4_000
MAX_TOOL_ARGUMENT_CHARS = 8_000
MAX_TOOL_CALLS = 32
MAX_LINE_BYTES = 1_048_576
MEMORY_RECORDS = 500
FILE_RECORDS = 5_000
RETENTION_DAYS = 30
DAILY_DAYS = 14

_STDERR_LOCK = threading.Lock()


def _warn(message: str) -> None:
    with _STDERR_LOCK:
        sys.stderr.write(f"openai-proxy: {message}\n")


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return max(0, int(value))


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n… [truncated]"


def _safe_time(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _day_key(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(timestamp))


def _empty_day() -> dict:
    return {
        "requests": 0,
        "ok": 0,
        "errors": 0,
        "prompt": 0,
        "completion": 0,
        "total": 0,
        "reused": 0,
        "cached": 0,
        "cache_reported": 0,
        "cache_estimated": 0,
        "models": {},
    }


def _fingerprints(request: Any, key: bytes) -> list[bytes]:
    """Compare four-character blocks without keeping a plaintext prompt."""
    prompt = request.get("prompt") if isinstance(request, dict) else None
    if not isinstance(prompt, str):
        return []
    digest = hashlib.blake2b(key=key, digest_size=16)
    blocks = []
    for start in range(0, min(len(prompt), MAX_PROMPT_CHARS), 4):
        digest.update(prompt[start:start + 4].encode("utf-8", "surrogatepass"))
        blocks.append(digest.digest())
    return blocks


def _metadata(record: dict) -> dict:
    """Allow only known fields, including when reading older journal formats."""
    result = {name: record[name] for name in (
        "id", "time", "iso", "model", "requested_model", "effort", "mode", "status",
        "stream", "interrupted", "latency_ms", "messages", "tools",
    ) if isinstance(record.get(name), (str, int, float))}
    for name, keys in (("usage", ("prompt", "completion", "total", "cached", "reasoning")),
                       ("tokens", ("prompt", "completion", "total", "cached", "matched", "reused", "new"))):
        data = record.get(name)
        if isinstance(data, dict):
            result[name] = {k: _int(data[k]) for k in keys if k in data and data[k] is not None}
            result[name].setdefault("cached", None)
            if name == "tokens":
                result[name]["cache_source"] = "reported" if data.get("cache_source") == "reported" else "estimated"
    result.update(request={}, response={}, error=None)
    error = record.get("error")
    if isinstance(error, dict) and isinstance(error.get("status"), int):
        result["error"] = {"status": error["status"]}
    return result


def usage_summary(usage: dict | None) -> dict:
    """Flatten an OpenAI `usage` object for the journal."""
    data = usage if isinstance(usage, dict) else {}
    prompt = _int(data.get("prompt_tokens"))
    completion = _int(data.get("completion_tokens"))
    total = _int(data.get("total_tokens")) or prompt + completion
    details = data.get("prompt_tokens_details")
    cached: int | None = None
    if isinstance(details, dict):
        raw = details.get("cached_tokens")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            cached = _int(raw)
    completion_details = data.get("completion_tokens_details")
    reasoning = 0
    if isinstance(completion_details, dict):
        reasoning = _int(completion_details.get("reasoning_tokens"))
    return {
        "prompt": prompt,
        "completion": completion,
        "total": total,
        "cached": cached,
        "reasoning": reasoning,
    }


def _summary(record: dict) -> dict:
    """Light record for the request list: no prompt or response text."""
    request = record.get("request") if isinstance(record.get("request"), dict) else {}
    response = record.get("response") if isinstance(record.get("response"), dict) else {}
    text = request.get("user") or response.get("text") or ""
    preview = " ".join(str(text).split())[:140]
    error = record.get("error") if isinstance(record.get("error"), dict) else {}
    return {
        "id": record.get("id"),
        "time": record.get("time"),
        "iso": record.get("iso"),
        "model": record.get("model"),
        "requested_model": record.get("requested_model"),
        "effort": record.get("effort"),
        "mode": record.get("mode"),
        "status": record.get("status"),
        "stream": bool(record.get("stream")),
        "interrupted": bool(record.get("interrupted")),
        "latency_ms": _int(record.get("latency_ms")),
        "messages": _int(record.get("messages")),
        "tools": _int(record.get("tools")),
        "tokens": record.get("tokens") or {},
        "preview": preview,
        "error": error.get("message"),
    }


class RequestLog:
    """Ring buffer of requests plus optional JSONL persistence."""

    def __init__(self, path: str | None = None, *, include_content: bool = False) -> None:
        self._lock = threading.Lock()
        self._records: deque[dict] = deque()
        self._by_id: dict[str, dict] = {}
        self._daily: dict[str, dict] = {}
        self._models: dict[str, dict] = {}
        self._include_content = include_content
        self._hash_key = os.urandom(32)
        self._last_prompt: list[bytes] = []
        self._file_count = 0
        self._next_expiry = math.inf
        self._needs_separator = False
        self._total = 0
        self._path = os.path.expanduser(path) if path else None
        self._file_ok = True
        if self._path:
            self._load()

    # -- write ---

    def add(self, record: dict) -> dict:
        """Store a finished request and compute its token breakdown."""
        blocks = _fingerprints(record.get("request"), self._hash_key)
        payload = _metadata(record)
        if self._include_content:
            payload = json.loads(json.dumps(record, ensure_ascii=False, default=str))
        with self._lock:
            payload["time"] = float(payload.get("time") or time.time())
            payload.setdefault("id", "req_" + uuid.uuid4().hex[:24])
            payload.setdefault("status", "ok")
            if not isinstance(payload.get("request"), dict):
                payload["request"] = {}
            if not isinstance(payload.get("response"), dict):
                payload["response"] = {}
            if self._include_content:
                self._clip(payload)

            usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            prompt = _int(usage.get("prompt"))
            completion = _int(usage.get("completion"))
            total = _int(usage.get("total")) or prompt + completion
            cached = usage.get("cached")
            cached = cached if isinstance(cached, int) and not isinstance(cached, bool) else None
            matched = 0
            for previous, current in zip(self._last_prompt, blocks):
                if previous != current:
                    break
                matched += 1
            self._last_prompt = blocks
            reused = cached if cached is not None else matched
            reused = min(reused, prompt)
            payload["tokens"] = {
                "prompt": prompt,
                "completion": completion,
                "total": total,
                "cached": cached,
                "matched": matched,
                "reused": reused,
                "new": max(0, prompt - reused),
                "cache_source": "reported" if cached is not None else "estimated",
            }
            payload["iso"] = time.strftime(
                "%Y-%m-%dT%H:%M:%S%z", time.localtime(payload["time"])
            )
            self._ingest(payload)
            self._persist(payload)
            return payload

    @staticmethod
    def _clip(record: dict) -> None:
        request = record.get("request")
        if isinstance(request, dict):
            request["system"] = _clip(request.get("system"), MAX_TEXT_CHARS)
            request["user"] = _clip(request.get("user"), MAX_TEXT_CHARS)
            request["prompt"] = _clip(request.get("prompt"), MAX_PROMPT_CHARS)
        response = record.get("response")
        if isinstance(response, dict):
            response["text"] = _clip(response.get("text"), MAX_TEXT_CHARS)
            response["reasoning"] = _clip(response.get("reasoning"), MAX_REASONING_CHARS)
            calls = response.get("tool_calls")
            response["tool_calls"] = []
            remaining = MAX_TOOL_ARGUMENT_CHARS
            for call in calls[:MAX_TOOL_CALLS] if isinstance(calls, list) else []:
                if not isinstance(call, dict):
                    continue
                args = call.get("arguments", "")
                if not isinstance(args, str):
                    args = json.dumps(args, ensure_ascii=False)
                clipped = _clip(args, remaining)[:remaining]
                remaining -= len(clipped)
                response["tool_calls"].append({
                    "name": _clip(call.get("name"), 256), "arguments": clipped,
                })
        error = record.get("error")
        if isinstance(error, dict):
            error["message"] = _clip(error.get("message"), 2_000)

    @staticmethod
    def _tokens_for(record: dict) -> dict:
        usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        prompt = _int(usage.get("prompt"))
        completion = _int(usage.get("completion"))
        total = _int(usage.get("total")) or prompt + completion
        cached = usage.get("cached")
        cached = cached if isinstance(cached, int) and not isinstance(cached, bool) else None
        reused = min(cached if cached is not None else 0, prompt)
        return {
            "prompt": prompt,
            "completion": completion,
            "total": total,
            "cached": cached,
            "matched": 0,
            "reused": reused,
            "new": max(0, prompt - reused),
            "cache_source": "reported" if cached is not None else "estimated",
        }

    def _ingest(self, record: dict) -> None:
        self._records.append(record)
        self._by_id[record["id"]] = record
        while len(self._records) > MEMORY_RECORDS:
            removed = self._records.popleft()
            self._by_id.pop(removed.get("id"), None)
        self._total += 1

        tokens = record.get("tokens") or {}
        day = _day_key(record["time"])
        slot = self._daily.setdefault(day, _empty_day())
        slot["requests"] += 1
        if record.get("status") == "ok":
            slot["ok"] += 1
        else:
            slot["errors"] += 1
        slot["prompt"] += _int(tokens.get("prompt"))
        slot["completion"] += _int(tokens.get("completion"))
        slot["total"] += _int(tokens.get("total"))
        slot["reused"] += _int(tokens.get("reused"))
        slot["cached"] += _int(tokens.get("cached"))
        if tokens.get("cache_source") == "reported":
            slot["cache_reported"] += 1
        else:
            slot["cache_estimated"] += 1

        model = str(record.get("model") or "unknown")
        slot["models"][model] = slot["models"].get(model, 0) + _int(tokens.get("total"))
        bucket = self._models.setdefault(model, {"requests": 0, "total": 0})
        bucket["requests"] += 1
        bucket["total"] += _int(tokens.get("total"))

    # -- read ---

    def summary(self) -> dict:
        with self._lock:
            now = time.time()
            today_key = _day_key(now)
            today = self._daily.get(today_key) or _empty_day()
            days: list[dict] = []
            for offset in range(DAILY_DAYS - 1, -1, -1):
                key = _day_key(now - offset * 86_400)
                item = self._daily.get(key) or _empty_day()
                days.append(
                    {
                        "date": key,
                        "requests": item["requests"],
                        "prompt": item["prompt"],
                        "completion": item["completion"],
                        "total": item["total"],
                        "reused": item["reused"],
                    }
                )
            prompt = _int(today["prompt"])
            reused = _int(today["reused"])
            cache_percent = round(reused * 100 / prompt, 1) if prompt else 0.0
            last = self._records[-1].get("time") if self._records else None
            return {
                "today": {
                    "date": today_key,
                    "requests": today["requests"],
                    "ok": today["ok"],
                    "errors": today["errors"],
                    "prompt": today["prompt"],
                    "completion": today["completion"],
                    "total": today["total"],
                    "reused": today["reused"],
                    "new": max(0, _int(today["prompt"]) - reused),
                    "cached": today["cached"],
                    "cache_percent": cache_percent,
                    "cache_reported": today["cache_reported"],
                    "cache_estimated": today["cache_estimated"],
                    "models": [
                        {"id": model, "total": total}
                        for model, total in sorted(
                            today["models"].items(), key=lambda pair: (-pair[1], pair[0])
                        )
                    ],
                },
                "days": days,
                "requests_total": self._total,
                "last_request_at": last,
                "log_path": self._path,
                "models": [
                    {"id": model, "requests": bucket["requests"], "total": bucket["total"]}
                    for model, bucket in sorted(
                        self._models.items(), key=lambda pair: (-pair[1]["requests"], pair[0])
                    )
                ],
            }

    def list_records(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        query: str = "",
        model: str = "",
        status: str = "",
    ) -> tuple[list[dict], int]:
        needle = query.strip().lower()
        with self._lock:
            found: list[dict] = []
            for record in reversed(self._records):
                if model and model not in (record.get("model"), record.get("requested_model")):
                    continue
                if status == "error" and record.get("status") == "ok":
                    continue
                if status == "ok" and record.get("status") != "ok":
                    continue
                if needle and not self._matches(record, needle):
                    continue
                found.append(_summary(record))
            total = len(found)
            return found[offset : offset + limit], total

    @staticmethod
    def _matches(record: dict, needle: str) -> bool:
        request = record.get("request") if isinstance(record.get("request"), dict) else {}
        response = record.get("response") if isinstance(record.get("response"), dict) else {}
        error = record.get("error") if isinstance(record.get("error"), dict) else {}
        fields = [
            record.get("model"),
            record.get("requested_model"),
            request.get("system"),
            request.get("user"),
            request.get("prompt"),
            response.get("text"),
            error.get("message"),
        ]
        return any(needle in str(value).lower() for value in fields if value)

    def get(self, request_id: str) -> dict | None:
        with self._lock:
            return self._by_id.get(request_id)

    # -- persistence ---

    @staticmethod
    def _open(path: str, flags: int, mode: str):
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("expected a regular, unlinked journal file")
            os.fchmod(fd, 0o600)
            return os.fdopen(fd, mode)
        except Exception:
            os.close(fd)
            raise

    def _load(self, *, startup: bool = True) -> None:
        if not self._path:
            return
        try:
            with self._open(self._path, os.O_RDONLY, "rb") as stream:
                self._scan(stream, startup)
        except FileNotFoundError:
            if not startup:
                raise
        except OSError as exc:
            self._file_ok = False
            _warn(f"could not read or compact the request journal: {exc}")

    def _scan(self, stream, startup: bool) -> None:
        # Store offsets, not decoded rows. Even a huge legacy tool call must
        # survive compaction unchanged without being loaded into memory.
        kept: deque[tuple[int, int, float]] = deque(maxlen=FILE_RECORDS)
        now = time.time()
        compact = False
        while True:
            start = stream.tell()
            line = stream.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            expiry = math.inf
            if len(line) > MAX_LINE_BYTES:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE_BYTES)
            else:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                        continue
                    timestamp = _safe_time(row.get("time"))
                    if not math.isfinite(timestamp):
                        continue
                    _day_key(timestamp)
                except (ValueError, OverflowError, OSError, RecursionError):
                    continue
                expiry = timestamp + RETENTION_DAYS * 86_400
                if expiry < now:
                    compact = True
                    continue
            compact |= len(kept) == FILE_RECORDS
            kept.append((start, stream.tell() - start, expiry))

        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            self._needs_separator = stream.read(1) != b"\n"
        self._file_count = len(kept)
        self._next_expiry = min((expiry for _, _, expiry in kept), default=math.inf)
        if startup:
            for start, length, _ in kept:
                if length > MAX_LINE_BYTES:
                    continue
                stream.seek(start)
                row = json.loads(stream.read(length))
                if self._include_content:
                    self._clip(row)
                else:
                    row = _metadata(row)
                row.setdefault("status", "ok")
                if not isinstance(row.get("tokens"), dict):
                    row["tokens"] = self._tokens_for(row)
                self._ingest(row)
            if self._records:
                self._last_prompt = _fingerprints(self._records[-1].get("request"), self._hash_key)
        if compact:
            self._rewrite(stream, kept)

    def _persist(self, record: dict) -> None:
        if not self._path or not self._file_ok:
            return
        try:
            directory = os.path.dirname(self._path)
            if directory:
                os.makedirs(directory, mode=0o700, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False).encode("utf-8", "backslashreplace") + b"\n"
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            with self._open(self._path, flags, "ab") as stream:
                stream.write(b"\n" + line if self._needs_separator else line)
            self._needs_separator = False
            self._file_count += 1
            self._next_expiry = min(self._next_expiry, record["time"] + RETENTION_DAYS * 86_400)
            # Amortize rewrites instead of copying the entire file on every append.
            if self._file_count >= FILE_RECORDS + max(1, FILE_RECORDS // 20) or time.time() > self._next_expiry:
                self._load(startup=False)
        except OSError as exc:
            self._file_ok = False
            _warn(f"request journal disabled: {exc}")

    def _rewrite(self, source, kept: deque[tuple[int, int, float]]) -> None:
        path = self._path
        if not path:
            return
        fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".journal-")
        try:
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o600)
                for start, length, _ in kept:
                    source.seek(start)
                    while length:
                        chunk = source.read(min(length, 65536))
                        if not chunk:
                            raise OSError("journal truncated during compaction")
                        output.write(chunk)
                        length -= len(chunk)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

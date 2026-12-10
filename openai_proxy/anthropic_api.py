"""Anthropic Messages API on top of the Chat Completions core.

`POST /v1/messages` is the route Claude Code and other Anthropic clients send.
This module only translates: a Messages request becomes a chat.completions
body, and the answer comes back as a message object or as the Anthropic SSE
event sequence. It knows nothing about the mock or the Antigravity bridge.

Supported here: `system`, `user` and `assistant` roles, `tool_use` /
`tool_result` history, custom tools (`input_schema`), `tool_choice`,
`stop_sequences`, `max_tokens`, `temperature`, `top_p`, and `thinking` (mapped
onto `reasoning_effort`). Server-side Anthropic tools (`web_search`,
`computer_*`, `bash_*`) have no `input_schema` and are dropped: the backend
cannot emulate them.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Iterable, Iterator

# chat.completion finish_reason -> Messages stop_reason
STOP_REASONS = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "content_filter": "refusal",
}


def _blocks(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def _text(blocks: Iterable[dict]) -> str:
    parts = []
    for block in blocks:
        if block.get("type") != "text":
            continue
        piece = block.get("text")
        if isinstance(piece, str) and piece:
            parts.append(piece)
    return "\n".join(parts)


def _input_object(arguments: Any) -> dict:
    """Tool arguments as an object: `tool_use.input` is JSON, not a schema."""
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str) and arguments.strip():
        try:
            parsed = json.loads(arguments)
        except ValueError:
            return {"input": arguments}
        return parsed if isinstance(parsed, dict) else {"output": parsed}
    return {}


def _chat_tool(tool: dict) -> dict | None:
    """Custom Anthropic tool -> chat `function` tool; server tools are dropped."""
    name = tool.get("name")
    schema = tool.get("input_schema")
    if not isinstance(name, str) or not name or not isinstance(schema, dict):
        return None
    function: dict[str, Any] = {"name": name, "parameters": schema}
    description = tool.get("description")
    if isinstance(description, str) and description:
        function["description"] = description
    return {"type": "function", "function": function}


def _tool_choice(choice: Any) -> Any:
    if isinstance(choice, str):
        return choice if choice in {"auto", "none", "required"} else None
    if not isinstance(choice, dict):
        return None
    kind = choice.get("type")
    if kind in {"auto", "none"}:
        return kind
    if kind == "any":
        return "required"
    if kind == "tool" and isinstance(choice.get("name"), str) and choice["name"]:
        return {"type": "function", "function": {"name": choice["name"]}}
    return None


def thinking_enabled(body: dict) -> bool:
    thinking = body.get("thinking")
    return isinstance(thinking, dict) and thinking.get("type") == "enabled"


def _effort(thinking: Any) -> str | None:
    """Thinking budget -> reasoning effort: the backend picks the level."""
    if not isinstance(thinking, dict) or thinking.get("type") != "enabled":
        return None
    budget = thinking.get("budget_tokens")
    if not isinstance(budget, int) or budget <= 0:
        return None
    if budget < 2048:
        return "low"
    if budget < 8192:
        return "medium"
    return "high"


def to_chat_request(body: dict) -> dict:
    """Translate a Messages request into a chat.completions body."""
    messages: list[dict[str, Any]] = []

    system = _text(_blocks(body.get("system")))
    if system:
        messages.append({"role": "system", "content": system})

    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        blocks = _blocks(message.get("content"))

        if message.get("role") == "assistant":
            text = _text(blocks)
            calls = []
            for block in blocks:
                if block.get("type") != "tool_use":
                    continue
                name = block.get("name")
                if not isinstance(name, str) or not name:
                    continue
                calls.append(
                    {
                        "id": str(block.get("id") or f"toolu_{uuid.uuid4().hex[:20]}"),
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                        },
                    }
                )
            if not text and not calls:
                continue
            entry: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                entry["tool_calls"] = calls
            messages.append(entry)
            continue

        # A user turn carries tool results and, possibly, text after them.
        results = [block for block in blocks if block.get("type") == "tool_result"]
        for block in results:
            inner = block.get("content")
            if isinstance(inner, list):
                result_text = _text(_blocks(inner))
            elif inner is None:
                result_text = ""
            else:
                result_text = str(inner)
            if not result_text and block.get("is_error"):
                result_text = "error"
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(block.get("tool_use_id") or ""),
                    "content": result_text,
                }
            )
        text = _text(blocks)
        if text or not results:
            messages.append({"role": "user", "content": text})

    chat: dict[str, Any] = {"model": body.get("model"), "messages": messages}

    max_tokens = body.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        chat["max_tokens"] = max_tokens
    for key in ("temperature", "top_p"):
        value = body.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            chat[key] = value
    stops = body.get("stop_sequences")
    if isinstance(stops, list):
        sequences = [item for item in stops if isinstance(item, str) and item]
        if sequences:
            chat["stop"] = sequences

    converted = [
        declaration
        for declaration in (_chat_tool(tool) for tool in body.get("tools") or [] if isinstance(tool, dict))
        if declaration is not None
    ]
    if converted:
        chat["tools"] = converted
        choice = _tool_choice(body.get("tool_choice"))
        if choice is not None:
            chat["tool_choice"] = choice

    effort = _effort(body.get("thinking"))
    if effort:
        chat["reasoning_effort"] = effort
    return chat


def _usage(usage: dict) -> dict:
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    out: dict[str, Any] = {"input_tokens": prompt, "output_tokens": completion}
    if cached:
        out["cache_read_input_tokens"] = cached
    return out


def message_from_chat(payload: dict, *, model: str = "", thinking: bool = False) -> dict:
    """Translate a chat.completion payload into a Messages response."""
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content: list[dict[str, Any]] = []

    reasoning = message.get("reasoning_content")
    if thinking and isinstance(reasoning, str) and reasoning:
        # Anthropic clients expect thinking blocks when they asked for them;
        # the signature is empty because the backend's own one is not portable.
        content.append({"type": "thinking", "thinking": reasoning, "signature": ""})

    text = message.get("content")
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})

    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        content.append(
            {
                "type": "tool_use",
                "id": str(call.get("id") or f"toolu_{uuid.uuid4().hex[:20]}"),
                "name": str(function.get("name") or ""),
                "input": _input_object(function.get("arguments")),
            }
        )

    if not content:
        content.append({"type": "text", "text": ""})

    return {
        "id": "msg_" + uuid.uuid4().hex[:24],
        "type": "message",
        "role": "assistant",
        "model": str(payload.get("model") or model),
        "content": content,
        "stop_reason": STOP_REASONS.get(str(choice.get("finish_reason") or "stop"), "end_turn"),
        "stop_sequence": None,
        "usage": _usage(payload.get("usage") or {}),
    }


def stream_events(
    events: Iterable[dict],
    *,
    model: str,
    message_id: str,
    input_tokens: int,
    thinking: bool = False,
) -> Iterator[tuple[str, dict]]:
    """Turn backend events into Anthropic SSE events, block by block."""
    yield (
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 1},
            },
        },
    )

    index = -1
    open_kind: str | None = None
    stop_reason = "end_turn"
    output_tokens = 0

    for event in events:
        reasoning = event.get("reasoning")
        if thinking and reasoning:
            if open_kind != "thinking":
                if open_kind is not None:
                    yield "content_block_stop", {"type": "content_block_stop", "index": index}
                index += 1
                open_kind = "thinking"
                yield (
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "thinking", "thinking": "", "signature": ""},
                    },
                )
            yield (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "thinking_delta", "thinking": str(reasoning)},
                },
            )

        piece = event.get("text")
        if piece:
            if open_kind != "text":
                if open_kind is not None:
                    yield "content_block_stop", {"type": "content_block_stop", "index": index}
                index += 1
                open_kind = "text"
                yield (
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            yield (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "text_delta", "text": str(piece)},
                },
            )

        for call in event.get("tool_calls") or []:
            function = call.get("function") or {}
            if open_kind is not None:
                yield "content_block_stop", {"type": "content_block_stop", "index": index}
                open_kind = None
            index += 1
            yield (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {
                        "type": "tool_use",
                        "id": str(call.get("id") or f"toolu_{uuid.uuid4().hex[:20]}"),
                        "name": str(function.get("name") or ""),
                        "input": {},
                    },
                },
            )
            yield (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": str(function.get("arguments") or "{}"),
                    },
                },
            )
            yield "content_block_stop", {"type": "content_block_stop", "index": index}

        if event.get("finish"):
            stop_reason = STOP_REASONS.get(str(event["finish"]), "end_turn")
        if event.get("usage"):
            output_tokens = int((event["usage"] or {}).get("completion_tokens") or 0)

    if open_kind is not None:
        yield "content_block_stop", {"type": "content_block_stop", "index": index}
    elif index < 0:
        # No content at all: Anthropic still expects one (empty) block.
        yield (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        )
        yield "content_block_stop", {"type": "content_block_stop", "index": 0}

    yield (
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        },
    )
    yield "message_stop", {"type": "message_stop"}

"""OpenAI Responses API on top of the Chat Completions core.

`POST /v1/responses` is the route Codex sends. This module only translates: a
Responses request becomes a chat.completions body, and the answer comes back as
a response object with `output` items, or as the `response.*` SSE events.

Supported here: `instructions`, `input` (a string or an item list with
`message`, `function_call` and `function_call_output` items), custom `function`
tools, `tool_choice`, `max_output_tokens`, `temperature`, `top_p`,
`text.format` and `reasoning.effort`. Built-in tools (`web_search`,
`file_search`, `computer_use`) and `previous_response_id` are not emulated.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Iterable, Iterator

# chat.completion finish_reason -> Responses stop_reason for the journal
FINISH_REASONS = {
    "stop": "end_turn",
    "length": "max_output_tokens",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
}


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts: list[str] = []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") not in {"input_text", "output_text", "text"}:
                continue
            piece = part.get("text")
            if isinstance(piece, str) and piece:
                parts.append(piece)
    return "\n".join(parts)


def _call_arguments(arguments: Any) -> str:
    if isinstance(arguments, str):
        return arguments
    if arguments is None:
        return "{}"
    return json.dumps(arguments, ensure_ascii=False)


def _output_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return _content_text(output)
    if output is None:
        return ""
    return json.dumps(output, ensure_ascii=False)


def _input_messages(value: Any) -> list[dict[str, Any]]:
    """Responses `input` -> chat messages: text, calls and their outputs."""
    if isinstance(value, str):
        return [{"role": "user", "content": value}] if value else []

    messages: list[dict[str, Any]] = []
    for item in value or []:
        if isinstance(item, str):
            if item:
                messages.append({"role": "user", "content": item})
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get("type")

        if kind == "function_call":
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:24]}"),
                            "type": "function",
                            "function": {
                                "name": str(item.get("name") or ""),
                                "arguments": _call_arguments(item.get("arguments")),
                            },
                        }
                    ],
                }
            )
            continue
        if kind == "function_call_output":
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(item.get("call_id") or ""),
                    "content": _output_text(item.get("output")),
                }
            )
            continue
        if kind == "reasoning":
            continue

        role = item.get("role")
        text = _content_text(item.get("content"))
        if not text:
            continue
        if role in {"system", "developer"}:
            messages.append({"role": "system", "content": text})
        elif role == "assistant":
            messages.append({"role": "assistant", "content": text})
        elif role in {None, "user"}:
            messages.append({"role": "user", "content": text})
    return messages


def _chat_tool(tool: dict) -> dict | None:
    """Responses `function` tool -> chat tool; built-in tool kinds are dropped."""
    if tool.get("type") not in {None, "function"}:
        return None
    function = tool.get("function")
    source = function if isinstance(function, dict) else tool
    name = source.get("name")
    if not isinstance(name, str) or not name:
        return None
    parameters = source.get("parameters")
    if not isinstance(parameters, dict) or not parameters:
        parameters = {"type": "object", "properties": {}}
    entry: dict[str, Any] = {"name": name, "parameters": parameters}
    description = source.get("description")
    if isinstance(description, str) and description:
        entry["description"] = description
    return {"type": "function", "function": entry}


def _tool_choice(choice: Any) -> Any:
    if isinstance(choice, str):
        return choice if choice in {"auto", "none", "required"} else None
    if isinstance(choice, dict) and choice.get("type") == "function":
        name = choice.get("name")
        if isinstance(name, str) and name:
            return {"type": "function", "function": {"name": name}}
    return None


def _response_format(text: Any) -> dict | None:
    if not isinstance(text, dict):
        return None
    fmt = text.get("format")
    if not isinstance(fmt, dict):
        return None
    kind = fmt.get("type")
    if kind == "json_object":
        return {"type": "json_object"}
    if kind == "json_schema":
        schema = fmt.get("schema")
        if not isinstance(schema, dict):
            return None
        spec: dict[str, Any] = {"name": str(fmt.get("name") or "response"), "schema": schema}
        if isinstance(fmt.get("strict"), bool):
            spec["strict"] = fmt["strict"]
        return {"type": "json_schema", "json_schema": spec}
    return None


def to_chat_request(body: dict) -> dict:
    """Translate a Responses request into a chat.completions body."""
    messages: list[dict[str, Any]] = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions:
        messages.append({"role": "system", "content": instructions})
    messages.extend(_input_messages(body.get("input")))

    chat: dict[str, Any] = {"model": body.get("model"), "messages": messages}

    max_tokens = body.get("max_output_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        chat["max_completion_tokens"] = max_tokens
    for key in ("temperature", "top_p"):
        value = body.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            chat[key] = value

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

    response_format = _response_format(body.get("text"))
    if response_format:
        chat["response_format"] = response_format

    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if isinstance(effort, str) and effort:
            chat["reasoning_effort"] = effort
    return chat


def _usage(usage: dict) -> dict:
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    cached = int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
    reasoning = int(((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
    return {
        "input_tokens": prompt,
        "input_tokens_details": {"cached_tokens": cached},
        "output_tokens": completion,
        "output_tokens_details": {"reasoning_tokens": reasoning},
        "total_tokens": int(usage.get("total_tokens") or prompt + completion),
    }


def _response_object(
    body: dict,
    *,
    response_id: str,
    created_at: int,
    model: str,
    output: list[dict],
    usage: dict | None,
    status: str,
    incomplete: dict | None = None,
    error: dict | None = None,
) -> dict:
    return {
        "id": response_id,
        "object": "response",
        "created_at": created_at,
        "status": status,
        "error": error,
        "incomplete_details": incomplete,
        "instructions": body.get("instructions"),
        "max_output_tokens": body.get("max_output_tokens"),
        "model": model,
        "output": output,
        "parallel_tool_calls": bool(body.get("parallel_tool_calls", True)),
        "previous_response_id": body.get("previous_response_id"),
        "reasoning": body.get("reasoning"),
        "store": bool(body.get("store", False)),
        "temperature": body.get("temperature"),
        "text": body.get("text") or {"format": {"type": "text"}},
        "tool_choice": body.get("tool_choice", "auto"),
        "tools": body.get("tools") or [],
        "top_p": body.get("top_p"),
        "truncation": body.get("truncation") or "disabled",
        "usage": usage,
        "user": body.get("user"),
        "metadata": body.get("metadata") or {},
    }


def response_from_chat(payload: dict, body: dict, *, model: str = "") -> dict:
    """Translate a chat.completion payload into a Responses response object."""
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    output: list[dict] = []

    text = message.get("content")
    if isinstance(text, str) and text:
        output.append(
            {
                "type": "message",
                "id": "msg_" + uuid.uuid4().hex[:24],
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        )

    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        output.append(
            {
                "type": "function_call",
                "id": "fc_" + uuid.uuid4().hex[:24],
                "call_id": str(call.get("id") or f"call_{uuid.uuid4().hex[:24]}"),
                "name": str(function.get("name") or ""),
                "arguments": _call_arguments(function.get("arguments")),
                "status": "completed",
            }
        )

    finish = str(choice.get("finish_reason") or "stop")
    incomplete = None
    status = "completed"
    if finish == "length":
        status = "incomplete"
        incomplete = {"reason": "max_output_tokens"}

    return _response_object(
        body,
        response_id="resp_" + uuid.uuid4().hex[:24],
        created_at=int(time.time()),
        model=str(payload.get("model") or model),
        output=output,
        usage=_usage(payload.get("usage") or {}),
        status=status,
        incomplete=incomplete,
    )


def failed_response(body: dict, model: str, error: dict) -> dict:
    """A terminal `failed` response object for the streamed error event."""
    return _response_object(
        body,
        response_id="resp_" + uuid.uuid4().hex[:24],
        created_at=int(time.time()),
        model=model,
        output=[],
        usage=None,
        status="failed",
        error=error,
    )


def stream_events(
    events: Iterable[dict], *, body: dict, model: str
) -> Iterator[tuple[str, dict]]:
    """Turn backend events into `response.*` SSE events, item by item."""
    response_id = "resp_" + uuid.uuid4().hex[:24]
    created_at = int(time.time())
    output: list[dict] = []

    def snapshot(status: str, usage: dict | None = None) -> dict:
        return _response_object(
            body,
            response_id=response_id,
            created_at=created_at,
            model=model,
            output=list(output),
            usage=usage,
            status=status,
        )

    yield "response.created", {"type": "response.created", "response": snapshot("in_progress")}
    yield "response.in_progress", {"type": "response.in_progress", "response": snapshot("in_progress")}

    text_item: dict | None = None
    text_index = -1
    text_parts: list[str] = []
    usage: dict | None = None

    def close_text() -> list[tuple[str, dict]]:
        nonlocal text_item
        if text_item is None:
            return []
        text = "".join(text_parts)
        part = {"type": "output_text", "text": text, "annotations": []}
        final = {
            "type": "message",
            "id": text_item["id"],
            "status": "completed",
            "role": "assistant",
            "content": [part],
        }
        events_out = [
            (
                "response.output_text.done",
                {
                    "type": "response.output_text.done",
                    "item_id": text_item["id"],
                    "output_index": text_index,
                    "content_index": 0,
                    "text": text,
                },
            ),
            (
                "response.content_part.done",
                {
                    "type": "response.content_part.done",
                    "item_id": text_item["id"],
                    "output_index": text_index,
                    "content_index": 0,
                    "part": part,
                },
            ),
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": text_index, "item": final},
            ),
        ]
        output.append(final)
        text_item = None
        return events_out

    for event in events:
        piece = event.get("text")
        if piece:
            if text_item is None:
                text_index = len(output)
                text_item = {
                    "type": "message",
                    "id": "msg_" + uuid.uuid4().hex[:24],
                    "status": "in_progress",
                    "role": "assistant",
                    "content": [],
                }
                yield (
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": text_index,
                        "item": text_item,
                    },
                )
                yield (
                    "response.content_part.added",
                    {
                        "type": "response.content_part.added",
                        "item_id": text_item["id"],
                        "output_index": text_index,
                        "content_index": 0,
                        "part": {"type": "output_text", "text": "", "annotations": []},
                    },
                )
            text_parts.append(str(piece))
            yield (
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": text_item["id"],
                    "output_index": text_index,
                    "content_index": 0,
                    "delta": str(piece),
                },
            )

        calls = event.get("tool_calls") or []
        if calls:
            for name, payload in close_text():
                yield name, payload
            for call in calls:
                function = call.get("function") or {}
                arguments = _call_arguments(function.get("arguments"))
                index = len(output)
                item_id = "fc_" + uuid.uuid4().hex[:24]
                call_id = str(call.get("id") or f"call_{uuid.uuid4().hex[:24]}")
                name = str(function.get("name") or "")
                yield (
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": index,
                        "item": {
                            "type": "function_call",
                            "id": item_id,
                            "call_id": call_id,
                            "name": name,
                            "arguments": "",
                            "status": "in_progress",
                        },
                    },
                )
                yield (
                    "response.function_call_arguments.delta",
                    {
                        "type": "response.function_call_arguments.delta",
                        "item_id": item_id,
                        "output_index": index,
                        "delta": arguments,
                    },
                )
                yield (
                    "response.function_call_arguments.done",
                    {
                        "type": "response.function_call_arguments.done",
                        "item_id": item_id,
                        "output_index": index,
                        "arguments": arguments,
                    },
                )
                done = {
                    "type": "function_call",
                    "id": item_id,
                    "call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "status": "completed",
                }
                yield (
                    "response.output_item.done",
                    {"type": "response.output_item.done", "output_index": index, "item": done},
                )
                output.append(done)

        if event.get("usage"):
            usage = event["usage"]

    for name, payload in close_text():
        yield name, payload
    yield "response.completed", {"type": "response.completed", "response": snapshot("completed", _usage(usage or {}))}

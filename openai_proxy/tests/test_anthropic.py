"""Tests for the Anthropic Messages route (`POST /v1/messages`).

Translation is checked as pure functions; the routes are exercised end to end
against the mock server and against the bridge with a fake upstream client, so
no network call is made anywhere here.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager

from openai_proxy.anthropic_api import message_from_chat, stream_events, to_chat_request
from openai_proxy.antigravity import ModelInfo
from openai_proxy.server import Config, make_server


@contextmanager
def serve(**overrides):
    server = make_server("127.0.0.1", 0, Config(**overrides))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(base, path, payload=None, *, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def sse_events(raw: bytes) -> list[tuple[str, dict]]:
    """Parse `event:`/`data:` blocks into (name, payload) pairs."""
    events = []
    for block in raw.decode().split("\n\n"):
        name, data = "", ""
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        if name and data:
            events.append((name, json.loads(data)))
    return events


MESSAGE = {
    "model": "claude-opus-5-5",
    "max_tokens": 256,
    "system": "You are terse.",
    "messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}]}],
}

WEATHER_TOOL = {
    "name": "get_weather",
    "description": "Weather in a city",
    "input_schema": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
}

TOOL_PAYLOAD = {
    "candidates": [
        {
            "content": {
                "parts": [
                    {
                        "functionCall": {"name": "get_weather", "args": {"city": "Bishkek"}},
                        "thoughtSignature": "sig-1",
                    }
                ]
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5, "totalTokenCount": 17},
}


class FakeAntigravity:
    """Stand-in for AntigravityClient: catalog, completion, stream."""

    def __init__(self, payload):
        self.payload = payload
        self.sent = []

    def models(self):
        return [ModelInfo("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)")]

    def generate(self, model, request):
        self.sent.append(request)
        return self.payload

    def stream(self, model, request):
        self.sent.append(request)
        yield self.payload

    def limits(self):
        return {"object": "limits", "groups": []}


class TranslationTest(unittest.TestCase):
    def test_system_tools_and_history(self):
        body = {
            "model": "claude-opus-5-5",
            "max_tokens": 100,
            "system": [{"type": "text", "text": "be brief"}],
            "messages": [
                {"role": "user", "content": "weather?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "checking"},
                        {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Bishkek"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "content": [{"type": "text", "text": "+25 C"}],
                        }
                    ],
                },
            ],
            "tools": [WEATHER_TOOL],
            "tool_choice": {"type": "any"},
            "stop_sequences": ["\n\nHuman:"],
        }
        chat = to_chat_request(body)

        self.assertEqual(chat["messages"][0], {"role": "system", "content": "be brief"})
        self.assertEqual(chat["messages"][1], {"role": "user", "content": "weather?"})
        assistant = chat["messages"][2]
        self.assertEqual(assistant["content"], "checking")
        call = assistant["tool_calls"][0]
        self.assertEqual(call["id"], "toolu_1")
        self.assertEqual(call["function"]["name"], "get_weather")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"city": "Bishkek"})
        result = chat["messages"][3]
        self.assertEqual(result["role"], "tool")
        self.assertEqual(result["tool_call_id"], "toolu_1")
        self.assertEqual(result["content"], "+25 C")

        self.assertEqual(chat["tools"][0]["function"]["name"], "get_weather")
        self.assertEqual(chat["tools"][0]["function"]["parameters"]["type"], "object")
        self.assertEqual(chat["tool_choice"], "required")
        self.assertEqual(chat["stop"], ["\n\nHuman:"])
        self.assertEqual(chat["max_tokens"], 100)

    def test_not_required_fields_are_left_out(self):
        chat = to_chat_request({"model": "claude-opus-5-5", "messages": [{"role": "user", "content": "hi"}]})
        self.assertNotIn("tools", chat)
        self.assertNotIn("tool_choice", chat)
        self.assertNotIn("max_tokens", chat)

    def test_server_tools_are_dropped(self):
        chat = to_chat_request(
            {
                "model": "claude-opus-5-5",
                "messages": [{"role": "user", "content": "hi"}],
                "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
            }
        )
        self.assertNotIn("tools", chat)

    def test_thinking_maps_to_effort(self):
        chat = to_chat_request(
            {
                "model": "claude-opus-5-5",
                "messages": [{"role": "user", "content": "hi"}],
                "thinking": {"type": "enabled", "budget_tokens": 4096},
            }
        )
        self.assertEqual(chat["reasoning_effort"], "medium")

    def test_message_from_chat_with_tool_use(self):
        payload = {
            "model": "gemini-4-hydrogen-medium",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": '{"city": "Bishkek"}'},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        }
        message = message_from_chat(payload)
        self.assertEqual(message["type"], "message")
        self.assertEqual(message["model"], "gemini-4-hydrogen-medium")
        self.assertEqual(message["stop_reason"], "tool_use")
        self.assertEqual(
            message["content"],
            [{"type": "tool_use", "id": "call_1", "name": "get_weather", "input": {"city": "Bishkek"}}],
        )
        self.assertEqual(message["usage"], {"input_tokens": 10, "output_tokens": 4})

    def test_empty_answer_has_one_text_block(self):
        payload = {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}], "usage": {}}
        self.assertEqual(message_from_chat(payload)["content"], [{"type": "text", "text": ""}])

    def test_stream_events_text_then_tool(self):
        events = [
            {"text": "hi "},
            {"text": "there"},
            {
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
                ]
            },
            {"finish": "tool_calls", "usage": {"completion_tokens": 7}},
        ]
        out = list(stream_events(events, model="claude-opus-5-5", message_id="msg_1", input_tokens=5))
        names = [name for name, _ in out]

        self.assertEqual(names[0], "message_start")
        self.assertEqual(names[-1], "message_stop")
        self.assertEqual(names[-2], "message_delta")
        self.assertEqual(out[0][1]["message"]["usage"]["input_tokens"], 5)
        self.assertEqual(out[-2][1]["delta"]["stop_reason"], "tool_use")
        self.assertEqual(out[-2][1]["usage"], {"output_tokens": 7})

        deltas = [payload["delta"] for name, payload in out if name == "content_block_delta"]
        self.assertEqual(deltas[0], {"type": "text_delta", "text": "hi "})
        self.assertEqual(deltas[-1]["type"], "input_json_delta")
        starts = [payload["content_block"]["type"] for name, payload in out if name == "content_block_start"]
        self.assertEqual(starts, ["text", "tool_use"])
        stops = [payload for name, payload in out if name == "content_block_stop"]
        self.assertEqual(len(stops), 2)  # one text block, one tool block

    def test_stream_events_without_content(self):
        out = list(stream_events([], model="claude-opus-5-5", message_id="msg_1", input_tokens=3))
        names = [name for name, _ in out]
        self.assertEqual(names, ["message_start", "content_block_start", "content_block_stop", "message_delta", "message_stop"])


class MockRouteTest(unittest.TestCase):
    def test_message_shape_and_usage(self):
        with serve() as base:
            status, headers, raw = request(base, "/v1/messages", MESSAGE)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["type"], "message")
        self.assertEqual(payload["role"], "assistant")
        self.assertEqual(payload["model"], "claude-opus-5-5")
        self.assertEqual(payload["stop_reason"], "end_turn")
        self.assertTrue(payload["id"].startswith("msg_"))
        self.assertEqual(payload["content"][0]["type"], "text")
        self.assertIn("[mock:claude-opus-5-5]", payload["content"][0]["text"])
        self.assertGreater(payload["usage"]["input_tokens"], 0)
        self.assertGreater(payload["usage"]["output_tokens"], 0)
        self.assertIn("x-request-id", {key.lower() for key in headers})

    def test_system_prompt_is_counted(self):
        with serve() as base:
            _, _, short_raw = request(base, "/v1/messages/count_tokens", MESSAGE)
            body = dict(MESSAGE, system="detail " * 500)
            _, _, long_raw = request(base, "/v1/messages/count_tokens", body)
        short = json.loads(short_raw)["input_tokens"]
        long = json.loads(long_raw)["input_tokens"]
        self.assertGreater(short, 0)
        self.assertGreater(long, short)

    def test_streaming_sse(self):
        with serve() as base:
            status, headers, raw = request(base, "/v1/messages", dict(MESSAGE, stream=True))
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        events = sse_events(raw)
        names = [name for name, _ in events]
        self.assertEqual(names[0], "message_start")
        self.assertEqual(names[-1], "message_stop")
        self.assertEqual(names[-2], "message_delta")
        text = "".join(
            payload["delta"]["text"]
            for name, payload in events
            if name == "content_block_delta" and payload["delta"]["type"] == "text_delta"
        )
        self.assertIn("[mock:claude-opus-5-5]", text)
        self.assertEqual(events[-2][1]["delta"]["stop_reason"], "end_turn")

    def test_unknown_model_error_shape(self):
        with serve() as base:
            status, _, raw = request(base, "/v1/messages", dict(MESSAGE, model="nope"))
        self.assertEqual(status, 404)
        payload = json.loads(raw)
        self.assertEqual(payload["type"], "error")
        self.assertEqual(payload["error"]["type"], "not_found_error")

    def test_x_api_key_is_accepted(self):
        with serve(api_key="local-key") as base:
            denied, _, _ = request(base, "/v1/messages", MESSAGE)
            allowed, _, raw = request(
                base, "/v1/messages", MESSAGE, headers={"x-api-key": "local-key"}
            )
        self.assertEqual(denied, 401)
        self.assertEqual(allowed, 200)
        self.assertEqual(json.loads(raw)["type"], "message")

    def test_rate_limit_returns_json_not_sse(self):
        with serve(rpm_scale=0.004, tpm_scale=100.0) as base:
            request(base, "/v1/messages", MESSAGE)
            request(base, "/v1/messages", MESSAGE)
            status, _, raw = request(base, "/v1/messages", dict(MESSAGE, stream=True))
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(raw)["error"]["type"], "rate_limit_error")


class BridgeRouteTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeAntigravity(TOOL_PAYLOAD)
        config = Config(antigravity=True, antigravity_client=self.client)
        self.server = make_server("127.0.0.1", 0, config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_tool_use_answers_and_system_reaches_upstream(self):
        body = {
            "model": "gemini-4-hydrogen-medium",
            "max_tokens": 512,
            "system": "You are terse.",
            "messages": [{"role": "user", "content": "weather in Bishkek?"}],
            "tools": [WEATHER_TOOL],
        }
        status, _, raw = request(self.base, "/v1/messages", body)
        self.assertEqual(status, 200)
        message = json.loads(raw)
        self.assertEqual(message["stop_reason"], "tool_use")
        block = message["content"][0]
        self.assertEqual(block["type"], "tool_use")
        self.assertEqual(block["name"], "get_weather")
        self.assertEqual(block["input"], {"city": "Bishkek"})
        self.assertTrue(block["id"].startswith("call_"))

        sent = self.client.sent[-1]
        self.assertEqual(sent["systemInstruction"]["parts"][0]["text"], "You are terse.")
        declaration = sent["tools"][0]["functionDeclarations"][0]
        self.assertEqual(declaration["name"], "get_weather")
        self.assertEqual(sent["contents"][0]["role"], "user")

    def test_tool_history_becomes_function_parts(self):
        body = {
            "model": "gemini-4-hydrogen-medium",
            "max_tokens": 512,
            "messages": [
                {"role": "user", "content": "weather?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "toolu_9", "name": "get_weather", "input": {"city": "Bishkek"}}
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "toolu_9", "content": "+25 C"}
                    ],
                },
            ],
            "tools": [WEATHER_TOOL],
        }
        status, _, _ = request(self.base, "/v1/messages", body)
        self.assertEqual(status, 200)
        contents = self.client.sent[-1]["contents"]
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "get_weather")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["response"], {"output": "+25 C"})

    def test_streaming_tool_use(self):
        body = {
            "model": "gemini-4-hydrogen-medium",
            "max_tokens": 512,
            "messages": [{"role": "user", "content": "weather?"}],
            "tools": [WEATHER_TOOL],
            "stream": True,
        }
        status, headers, raw = request(self.base, "/v1/messages", body)
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        events = sse_events(raw)
        deltas = [payload["delta"] for name, payload in events if name == "content_block_delta"]
        tool_deltas = [delta for delta in deltas if delta["type"] == "input_json_delta"]
        self.assertEqual(len(tool_deltas), 1)
        self.assertEqual(json.loads(tool_deltas[0]["partial_json"]), {"city": "Bishkek"})
        self.assertEqual(events[-2][1]["delta"]["stop_reason"], "tool_use")
        self.assertEqual(events[-1][0], "message_stop")

    def test_unknown_model_is_a_normal_404(self):
        body = dict(MESSAGE, model="no-such-model")
        status, _, raw = request(self.base, "/v1/messages", body)
        self.assertEqual(status, 404)
        payload = json.loads(raw)
        self.assertEqual(payload["type"], "error")
        self.assertEqual(payload["error"]["type"], "not_found_error")


if __name__ == "__main__":
    unittest.main()

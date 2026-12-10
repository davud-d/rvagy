"""Tests for the OpenAI Responses route (`POST /v1/responses`).

Translation is checked as pure functions; the route runs end to end against the
mock server and against the bridge with a fake upstream client.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager

from openai_proxy.antigravity import ModelInfo
from openai_proxy.responses_api import response_from_chat, stream_events, to_chat_request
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


def request(base, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def sse_events(raw: bytes) -> list[tuple[str, dict]]:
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


RESPONSE = {
    "model": "claude-opus-5-5",
    "instructions": "You are terse.",
    "input": "hello",
    "max_output_tokens": 256,
}

WEATHER_TOOL = {
    "type": "function",
    "name": "get_weather",
    "description": "Weather in a city",
    "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
    "strict": False,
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
    def test_input_items_become_messages(self):
        body = {
            "model": "claude-opus-5-5",
            "instructions": "be brief",
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "weather?"}]},
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": '{"city": "Bishkek"}',
                },
                {"type": "function_call_output", "call_id": "call_1", "output": "+25 C"},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "thanks"}]},
            ],
            "tools": [WEATHER_TOOL],
            "tool_choice": {"type": "function", "name": "get_weather"},
            "text": {"format": {"type": "json_schema", "name": "answer", "schema": {"type": "object"}}},
            "reasoning": {"effort": "high"},
        }
        chat = to_chat_request(body)

        self.assertEqual(chat["messages"][0], {"role": "system", "content": "be brief"})
        self.assertEqual(chat["messages"][1], {"role": "user", "content": "weather?"})
        call = chat["messages"][2]
        self.assertEqual(call["role"], "assistant")
        self.assertIsNone(call["content"])
        self.assertEqual(call["tool_calls"][0]["id"], "call_1")
        self.assertEqual(call["tool_calls"][0]["function"]["name"], "get_weather")
        result = chat["messages"][3]
        self.assertEqual(result["role"], "tool")
        self.assertEqual(result["tool_call_id"], "call_1")
        self.assertEqual(result["content"], "+25 C")
        self.assertEqual(chat["messages"][4], {"role": "user", "content": "thanks"})

        self.assertEqual(chat["tools"][0]["function"]["name"], "get_weather")
        self.assertEqual(chat["tool_choice"], {"type": "function", "function": {"name": "get_weather"}})
        self.assertEqual(chat["reasoning_effort"], "high")
        self.assertEqual(chat["response_format"]["json_schema"]["name"], "answer")

    def test_plain_string_input_and_builtin_tools(self):
        chat = to_chat_request(
            {
                "model": "claude-opus-5-5",
                "input": "hi",
                "tools": [{"type": "web_search"}, WEATHER_TOOL],
            }
        )
        self.assertEqual(chat["messages"], [{"role": "user", "content": "hi"}])
        self.assertEqual(len(chat["tools"]), 1)
        self.assertEqual(chat["tools"][0]["function"]["name"], "get_weather")

    def test_response_from_chat_with_function_call(self):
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
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 4,
                "total_tokens": 14,
                "completion_tokens_details": {"reasoning_tokens": 2},
            },
        }
        response = response_from_chat(payload, {"model": "claude-opus-5-5"})
        self.assertEqual(response["object"], "response")
        self.assertEqual(response["status"], "completed")
        self.assertTrue(response["id"].startswith("resp_"))
        item = response["output"][0]
        self.assertEqual(item["type"], "function_call")
        self.assertEqual(item["call_id"], "call_1")
        self.assertEqual(item["name"], "get_weather")
        self.assertEqual(json.loads(item["arguments"]), {"city": "Bishkek"})
        self.assertEqual(response["usage"]["input_tokens"], 10)
        self.assertEqual(response["usage"]["output_tokens_details"]["reasoning_tokens"], 2)
        self.assertEqual(response["usage"]["total_tokens"], 14)

    def test_length_finish_is_incomplete(self):
        payload = {"choices": [{"message": {"content": "cut"}, "finish_reason": "length"}], "usage": {}}
        response = response_from_chat(payload, {"model": "claude-opus-5-5"})
        self.assertEqual(response["status"], "incomplete")
        self.assertEqual(response["incomplete_details"], {"reason": "max_output_tokens"})

    def test_stream_events_text(self):
        events = [{"text": "hi "}, {"text": "there"}, {"finish": "stop", "usage": {"completion_tokens": 3}}]
        out = list(stream_events(events, body={"model": "claude-opus-5-5"}, model="claude-opus-5-5"))
        names = [name for name, _ in out]

        self.assertEqual(names[0], "response.created")
        self.assertEqual(names[-1], "response.completed")
        self.assertIn("response.output_item.added", names)
        self.assertIn("response.output_text.delta", names)
        self.assertIn("response.output_item.done", names)

        text = "".join(
            payload["delta"] for name, payload in out if name == "response.output_text.delta"
        )
        self.assertEqual(text, "hi there")
        completed = out[-1][1]["response"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["output"][0]["content"][0]["text"], "hi there")
        self.assertEqual(completed["usage"]["output_tokens"], 3)

    def test_stream_events_function_call(self):
        events = [
            {
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
                ]
            },
            {"finish": "tool_calls", "usage": {"completion_tokens": 5}},
        ]
        out = list(stream_events(events, body={"model": "claude-opus-5-5"}, model="claude-opus-5-5"))
        names = [name for name, _ in out]
        self.assertIn("response.function_call_arguments.delta", names)
        self.assertIn("response.function_call_arguments.done", names)
        done = [payload["item"] for name, payload in out if name == "response.output_item.done"]
        self.assertEqual(done[0]["type"], "function_call")
        self.assertEqual(done[0]["call_id"], "call_1")
        self.assertEqual(out[-1][1]["response"]["output"][0]["type"], "function_call")


class MockRouteTest(unittest.TestCase):
    def test_response_shape_and_usage(self):
        with serve() as base:
            status, headers, raw = request(base, "/v1/responses", RESPONSE)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["object"], "response")
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["model"], "claude-opus-5-5")
        self.assertEqual(payload["instructions"], "You are terse.")
        item = payload["output"][0]
        self.assertEqual(item["type"], "message")
        self.assertEqual(item["role"], "assistant")
        self.assertEqual(item["content"][0]["type"], "output_text")
        self.assertIn("[mock:claude-opus-5-5]", item["content"][0]["text"])
        self.assertGreater(payload["usage"]["input_tokens"], 0)
        self.assertEqual(
            payload["usage"]["total_tokens"],
            payload["usage"]["input_tokens"] + payload["usage"]["output_tokens"],
        )
        self.assertIn("x-request-id", {key.lower() for key in headers})

    def test_streaming_sse(self):
        with serve() as base:
            status, headers, raw = request(base, "/v1/responses", dict(RESPONSE, stream=True))
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        events = sse_events(raw)
        names = [name for name, _ in events]
        self.assertEqual(names[0], "response.created")
        self.assertEqual(names[-1], "response.completed")
        text = "".join(
            payload["delta"] for name, payload in events if name == "response.output_text.delta"
        )
        self.assertIn("[mock:claude-opus-5-5]", text)
        completed = events[-1][1]["response"]
        self.assertEqual(completed["status"], "completed")
        self.assertGreater(completed["usage"]["output_tokens"], 0)

    def test_unknown_model_error_shape(self):
        with serve() as base:
            status, _, raw = request(base, "/v1/responses", dict(RESPONSE, model="nope"))
        self.assertEqual(status, 404)
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "model_not_found")
        self.assertEqual(error["param"], "model")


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

    def test_function_call_answers_and_system_reaches_upstream(self):
        body = {
            "model": "gemini-4-hydrogen-medium",
            "instructions": "You are terse.",
            "input": "weather in Bishkek?",
            "tools": [WEATHER_TOOL],
            "max_output_tokens": 512,
        }
        status, _, raw = request(self.base, "/v1/responses", body)
        self.assertEqual(status, 200)
        response = json.loads(raw)
        item = response["output"][0]
        self.assertEqual(item["type"], "function_call")
        self.assertEqual(item["name"], "get_weather")
        self.assertEqual(json.loads(item["arguments"]), {"city": "Bishkek"})

        sent = self.client.sent[-1]
        self.assertEqual(sent["systemInstruction"]["parts"][0]["text"], "You are terse.")
        self.assertEqual(sent["tools"][0]["functionDeclarations"][0]["name"], "get_weather")

    def test_streaming_function_call(self):
        body = {
            "model": "gemini-4-hydrogen-medium",
            "input": "weather?",
            "tools": [WEATHER_TOOL],
            "stream": True,
        }
        status, headers, raw = request(self.base, "/v1/responses", body)
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        events = sse_events(raw)
        names = [name for name, _ in events]
        self.assertIn("response.function_call_arguments.done", names)
        self.assertEqual(names[-1], "response.completed")
        completed = events[-1][1]["response"]
        self.assertEqual(completed["output"][0]["type"], "function_call")

    def test_unknown_model_is_a_normal_404(self):
        status, _, raw = request(self.base, "/v1/responses", dict(RESPONSE, model="no-such-model"))
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["error"]["code"], "model_not_found")


if __name__ == "__main__":
    unittest.main()

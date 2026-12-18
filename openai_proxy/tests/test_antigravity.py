"""Tests for the Antigravity bridge: tokens, models, completions, streaming.

No live API calls are made: upstream and OAuth endpoints run locally on loopback.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openai_proxy.antigravity import (
    AntigravityClient,
    AntigravityError,
    Credentials,
    ModelInfo,
    TokenProvider,
    collapse_models,
    extract_tool_calls,
    make_tool_call,
    merge_models,
    normalize_limits,
    parse_cli_models,
    parse_models,
    parse_stored,
    resolve_model_id,
    sanitize_schema,
    split_effort_suffix,
    to_gemini_request,
    tool_calls_from_text,
    usage_from,
    user_agent,
)
from openai_proxy.server import Config, make_server


def free_port_server(handler_class):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def stop_server(server, thread=None):
    server.shutdown()
    server.server_close()


@contextmanager
def running(handler_class):
    server, base = free_port_server(handler_class)
    try:
        yield base, server
    finally:
        stop_server(server)


CHAT = {"model": "gemini-4-hydrogen-medium",
        "messages": [{"role": "user", "content": "hello"}]}

# Upstream catalog: thinking level is encoded in the ID, a model can have
# several variants, and some models have no levels at all.
CATALOG = {
    "gemini-4-hydrogen-low": {"displayName": "Gemini 4 Hydrogen (Low)"},
    "gemini-4-hydrogen-medium": {"displayName": "Gemini 4 Hydrogen (Medium)"},
    "gemini-4-hydrogen-high": {"displayName": "Gemini 4 Hydrogen (High)"},
    "gemini-4-neon-high": {"displayName": "Gemini 4 Neon (High)"},
    "gemini-4-neon-xhigh": {"displayName": "Gemini 4 Neon (XHigh)"},
    "claude-opus-5-5-high": {"displayName": "Claude Opus 5.5 (High)"},
    "claude-opus-5-5-max": {"displayName": "Claude Opus 5.5 (Max)"},
    "gemini-flash-latest": {"displayName": "Gemini Flash Latest"},
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Weather in a city",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "city name"}},
                "required": ["city"],
                "additionalProperties": False,
            },
        },
    }
]


def wants_text_tool(request: dict) -> bool:
    return "TEXT_TOOL" in json.dumps(request, ensure_ascii=False)


class FakeCloudCode(BaseHTTPRequestHandler):
    """Mocks v1internal using the same envelope as the live API."""

    protocol_version = "HTTP/1.1"
    calls: list[dict] = []

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) or b"{}"
        body = json.loads(raw)
        type(self).calls.append(
            {
                "path": self.path,
                "body": body,
                "auth": self.headers.get("authorization", ""),
                "user_agent": self.headers.get("user-agent", ""),
            }
        )
        path = self.path.split("?", 1)[0]
        if path.endswith(":loadCodeAssist"):
            return self._json(200, {"cloudaicompanionProject": "proj-42",
                                    "currentTier": {"name": "free"}})
        if path.endswith(":fetchAvailableModels"):
            return self._json(200, {"models": CATALOG})
        request = body.get("request") or {}
        if path.endswith(":generateContent"):
            if wants_text_tool(request):
                text = '<tool_use>{"name": "get_weather", "input": {"city": "Bishkek"}}</tool_use>'
                return self._json(200, {
                    "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4,
                                      "totalTokenCount": 13},
                })
            if request.get("tools"):
                return self._json(200, {
                    "candidates": [{"content": {"parts": [{"functionCall": {
                        "name": "get_weather", "args": {"city": "Bishkek"}}}]},
                        "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 3,
                                      "totalTokenCount": 12},
                })
            return self._json(200, {
                "candidates": [{"content": {"parts": [{"text": "hello"}, {"text": "!"}]},
                                "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 5,
                                  "thoughtsTokenCount": 3, "totalTokenCount": 19},
            })
        if path.endswith(":streamGenerateContent"):
            return self._sse(request)
        return self._json(404, {"error": {"message": "unknown method", "code": 404}})

    def _json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse(self, request=None):
        request = request or {}
        if wants_text_tool(request):
            text = '<tool_use>{"name": "get_weather", "input": {"city": "Bishkek"}}</tool_use>'
            events = [
                {"response": {"candidates": [{"content": {"parts": [{"text": text}]},
                                              "finishReason": "STOP"}],
                              "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4,
                                                "totalTokenCount": 13}}},
            ]
        elif request.get("tools"):
            events = [
                {"response": {"candidates": [{"content": {"parts": [{"functionCall": {
                    "name": "get_weather", "args": {"city": "Bishkek"}}}]},
                    "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 2,
                                      "totalTokenCount": 11}}},
            ]
        else:
            events = [
                {"response": {"candidates": [{"content": {"parts": [{"text": "hel"}]}}],
                              "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 1,
                                                "totalTokenCount": 12}}},
                {"response": {"candidates": [{"content": {"parts": [{"text": "lo"}]}}]}},
                {"response": {"candidates": [{"content": {"parts": [{"text": "!"}]},
                                              "finishReason": "STOP"}],
                              "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 3,
                                                "thoughtsTokenCount": 2, "totalTokenCount": 16}}},
            ]
        body = b"".join(
            b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n" for event in events
        ) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeTokens:
    def __init__(self, token="test-token"):
        self.value = token
        self.invalidations = 0

    def token(self):
        return self.value

    def invalidate(self):
        self.invalidations += 1


class ClientTest(unittest.TestCase):
    def setUp(self):
        FakeCloudCode.calls = []

    def test_models_resolve_project_and_display_names(self):
        with running(FakeCloudCode) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base)
            models = client.models()
        self.assertEqual([model.id for model in models], list(CATALOG))
        self.assertEqual(models[0].display_name, "Gemini 4 Hydrogen (Low)")
        paths = [call["path"] for call in FakeCloudCode.calls]
        self.assertTrue(paths[0].endswith(":loadCodeAssist"))
        self.assertEqual(FakeCloudCode.calls[1]["body"]["project"], "proj-42")

    def test_user_agent_matches_cli_format(self):
        # A bare `antigravity-client` User-Agent works only for `claude-*`,
        # while `gemini-4-*` returns 404 "Requested entity was not found".
        self.assertRegex(user_agent(), r"^antigravity/cli/\d+(?:\.\d+)+$")

    def test_client_sends_cli_user_agent(self):
        with running(FakeCloudCode) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base)
            client.models()
        sent = [call["user_agent"] for call in FakeCloudCode.calls]
        self.assertTrue(sent)
        for value in sent:
            self.assertRegex(value, r"^antigravity/cli/\d+(?:\.\d+)+$")

    def test_generate_sends_gemini_request(self):
        with running(FakeCloudCode) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base, project="proj-42")
            payload = client.generate(
                "claude-opus-5-5-max",
                to_gemini_request(
                    {
                        "model": "claude-opus-5-5-max",
                        "messages": [
                            {"role": "system", "content": "be concise"},
                            {"role": "user", "content": "hello"},
                            {"role": "assistant", "content": "hi there"},
                            {"role": "user", "content": "more"},
                        ],
                        "temperature": 0.2,
                        "max_tokens": 64,
                        "stop": ["\n\n"],
                    }
                ),
            )
        self.assertEqual(payload["candidates"][0]["finishReason"], "STOP")
        sent = FakeCloudCode.calls[-1]["body"]
        self.assertEqual(sent["model"], "claude-opus-5-5-max")
        self.assertEqual(sent["project"], "proj-42")
        request = sent["request"]
        self.assertEqual([item["role"] for item in request["contents"]], ["user", "model", "user"])
        self.assertEqual(request["systemInstruction"]["parts"][0]["text"], "be concise")
        self.assertEqual(request["generationConfig"]["temperature"], 0.2)
        self.assertEqual(request["generationConfig"]["maxOutputTokens"], 64)
        self.assertEqual(request["generationConfig"]["stopSequences"], ["\n\n"])

    def test_stream_yields_each_chunk(self):
        with running(FakeCloudCode) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base, project="proj-42")
            events = list(client.stream("gemini-4-hydrogen-medium",
                                        to_gemini_request(CHAT)))
        self.assertEqual(len(events), 3)
        self.assertEqual(events[-1]["candidates"][0]["finishReason"], "STOP")

    def test_401_retries_with_fresh_token(self):
        class Expiring(FakeCloudCode):
            seen = 0

            def do_POST(self):
                type(self).seen += 1
                if type(self).seen == 1:
                    length = int(self.headers.get("content-length") or 0)
                    self.rfile.read(length)
                    self._json(401, {"error": {"message": "expired"}})
                    return
                return super().do_POST()

        tokens = FakeTokens()
        with running(Expiring) as (base, _):
            client = AntigravityClient(tokens, base=base, project="proj-42")
            models = client.models()
        self.assertEqual(len(models), len(CATALOG))
        self.assertEqual(tokens.invalidations, 1)

    def test_http_error_carries_status_and_message(self):
        class Broken(FakeCloudCode):
            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                self.rfile.read(length)
                self._json(429, {"error": {"message": "quota exceeded"}})

        with running(Broken) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base, project="proj-42")
            with self.assertRaises(AntigravityError) as ctx:
                client.generate("gemini-4-hydrogen-medium", to_gemini_request(CHAT))
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("quota exceeded", str(ctx.exception))


class ProxyTest(unittest.TestCase):
    """End-to-end server tests for /v1/models and /v1/chat/completions with a fake upstream."""

    def setUp(self):
        FakeCloudCode.calls = []
        self.cloud, self.cloud_base = free_port_server(FakeCloudCode)
        client = AntigravityClient(FakeTokens(), base=self.cloud_base, project="proj-42")
        config = Config(antigravity=True, antigravity_client=client)
        self.server = make_server("127.0.0.1", 0, config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        stop_server(self.server)
        stop_server(self.cloud)

    def request(self, path, payload=None, method="GET"):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_models_endpoint_lists_upstream_catalog(self):
        status, _, body = self.request("/v1/models")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        ids = [item["id"] for item in payload["data"]]
        self.assertEqual(
            ids,
            ["gemini-4-hydrogen", "gemini-4-neon", "claude-opus-5-5", "gemini-flash-latest"],
        )
        self.assertEqual(payload["data"][0]["display_name"], "Gemini 4 Hydrogen")
        self.assertEqual(payload["data"][2]["display_name"], "Claude Opus 5.5")

    def test_single_model_and_unknown_model(self):
        status, _, body = self.request("/v1/models/gemini-4-hydrogen")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["display_name"], "Gemini 4 Hydrogen")

        # Suffixed IDs also resolve, returning the unsuffixed entry
        status, _, body = self.request("/v1/models/gemini-4-hydrogen-high")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["id"], "gemini-4-hydrogen")

        status, _, body = self.request("/v1/models/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "model_not_found")

    def test_chat_completion_shape_and_usage(self):
        status, headers, body = self.request("/v1/chat/completions", CHAT, method="POST")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["object"], "chat.completion")
        self.assertEqual(payload["choices"][0]["message"]["content"], "hello!")
        self.assertEqual(payload["choices"][0]["finish_reason"], "stop")
        usage = payload["usage"]
        self.assertEqual(usage["prompt_tokens"], 11)
        self.assertEqual(usage["completion_tokens"], 8)
        self.assertEqual(usage["total_tokens"], 19)
        self.assertEqual(usage["completion_tokens_details"]["reasoning_tokens"], 3)
        self.assertEqual(headers["openai-model"], "gemini-4-hydrogen-medium")

    def chat(self, model, **extra):
        body = {"model": model, "messages": [{"role": "user", "content": "hello"}], **extra}
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        return status, json.loads(raw)

    def sent_model(self) -> str:
        return FakeCloudCode.calls[-1]["body"]["model"]

    def test_effort_picks_level_in_model_id(self):
        status, payload = self.chat("claude-opus-5-5", reasoning_effort="high")
        self.assertEqual(status, 200)
        self.assertEqual(payload["model"], "claude-opus-5-5-high")
        self.assertEqual(self.sent_model(), "claude-opus-5-5-high")

    def test_effort_defaults_to_medium(self):
        status, payload = self.chat("gemini-4-hydrogen")
        self.assertEqual(status, 200)
        self.assertEqual(payload["model"], "gemini-4-hydrogen-medium")
        self.assertEqual(self.sent_model(), "gemini-4-hydrogen-medium")

    def test_xhigh_level(self):
        status, _ = self.chat("gemini-4-neon", reasoning_effort="xhigh")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent_model(), "gemini-4-neon-xhigh")

    def test_explicit_suffix_wins_over_effort(self):
        status, _ = self.chat("claude-opus-5-5-max", reasoning_effort="low")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent_model(), "claude-opus-5-5-max")

    def test_missing_level_falls_back(self):
        # no `low` level in catalog — fall back to closest available
        status, _ = self.chat("claude-opus-5-5", reasoning_effort="low")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent_model(), "claude-opus-5-5-high")

    def test_unknown_model_rejected(self):
        status, payload = self.chat("nope")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "model_not_found")

    def test_streaming_resolves_level(self):
        body = dict(CHAT, model="gemini-4-hydrogen", reasoning_effort="high", stream=True)
        status, headers, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        self.assertEqual(headers["openai-model"], "gemini-4-hydrogen-high")
        first = json.loads(raw.decode().splitlines()[0][len("data: ") :])
        self.assertEqual(first["model"], "gemini-4-hydrogen-high")

    def test_streaming_sse_and_usage_chunk(self):
        body = dict(CHAT, stream=True, stream_options={"include_usage": True})
        status, headers, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        events, done = [], False
        for line in raw.decode().splitlines():
            if not line.startswith("data: "):
                continue
            data = line[len("data: "):]
            if data == "[DONE]":
                done = True
                break
            events.append(json.loads(data))
        self.assertTrue(done)
        self.assertEqual(events[0]["choices"][0]["delta"]["role"], "assistant")
        text = "".join(
            event["choices"][0]["delta"].get("content", "")
            for event in events
            if event["choices"]
        )
        self.assertEqual(text, "hello!")
        self.assertEqual(events[-2]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(events[-1]["usage"]["total_tokens"], 16)

    def test_native_tool_call_round_trip(self):
        body = dict(CHAT, tools=TOOLS, tool_choice="auto")
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        choice = json.loads(raw)["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertIsNone(choice["message"]["content"])
        call = choice["message"]["tool_calls"][0]
        self.assertEqual(call["type"], "function")
        self.assertEqual(call["function"]["name"], "get_weather")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"city": "Bishkek"})

        sent = FakeCloudCode.calls[-1]["body"]["request"]
        declaration = sent["tools"][0]["functionDeclarations"][0]
        self.assertEqual(declaration["name"], "get_weather")
        self.assertEqual(declaration["parameters"]["properties"]["city"]["type"], "STRING")
        self.assertNotIn("additionalProperties", declaration["parameters"])
        self.assertEqual(sent["toolConfig"]["functionCallingConfig"]["mode"], "AUTO")

    def test_text_examples_stay_text_by_default(self):
        for stream in (False, True):
            body = dict(CHAT, messages=[{"role": "user", "content": "TEXT_TOOL: weather?"}],
                        tools=TOOLS, stream=stream)
            status, _, raw = self.request("/v1/chat/completions", body, method="POST")
            self.assertEqual(status, 200)
            self.assertIn(b'<tool_use>', raw)
            self.assertNotIn(b'"tool_calls"', raw)

    def test_text_tool_call_becomes_native(self):
        self.server.antigravity.text_tools = True
        body = dict(CHAT, messages=[{"role": "user", "content": "TEXT_TOOL: weather?"}], tools=TOOLS)
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        choice = json.loads(raw)["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        call = choice["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "get_weather")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"city": "Bishkek"})

    def test_streaming_tool_calls(self):
        body = dict(CHAT, tools=TOOLS, stream=True)
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        events = []
        for line in raw.decode().splitlines():
            if not line.startswith("data: "):
                continue
            data = line[len("data: ") :]
            if data == "[DONE]":
                break
            events.append(json.loads(data))
        deltas = [
            call
            for event in events
            for choice in event.get("choices") or []
            for call in (choice.get("delta") or {}).get("tool_calls") or []
        ]
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0]["type"], "function")
        self.assertEqual(deltas[0]["function"]["name"], "get_weather")
        self.assertEqual(json.loads(deltas[0]["function"]["arguments"]), {"city": "Bishkek"})
        finishes = [
            choice.get("finish_reason")
            for event in events
            for choice in event.get("choices") or []
            if choice.get("finish_reason")
        ]
        self.assertEqual(finishes, ["tool_calls"])

    def test_streaming_text_tool_call_becomes_native(self):
        self.server.antigravity.text_tools = True
        body = dict(
            CHAT,
            messages=[{"role": "user", "content": "TEXT_TOOL: weather?"}],
            tools=TOOLS,
            stream=True,
        )
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 200)
        events = [
            json.loads(line[len("data: ") :])
            for line in raw.decode().splitlines()
            if line.startswith("data: ") and line[len("data: ") :] != "[DONE]"
        ]
        deltas = [
            call
            for event in events
            for choice in event.get("choices") or []
            for call in (choice.get("delta") or {}).get("tool_calls") or []
        ]
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0]["function"]["name"], "get_weather")
        text = "".join(
            (choice.get("delta") or {}).get("content", "")
            for event in events
            for choice in event.get("choices") or []
        )
        self.assertEqual(text, "")

    def test_unknown_tool_type_rejected(self):
        body = dict(CHAT, tools=[{"type": "web_search"}])
        status, _, raw = self.request("/v1/chat/completions", body, method="POST")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "unsupported_value")


class TokenTest(unittest.TestCase):
    def test_parse_nested_secret(self):
        expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        raw = json.dumps(
            {
                "token": {
                    "access_token": "a" * 40,
                    "refresh_token": "r" * 40,
                    "expiry": expiry,
                    "expires_in": 3599,
                },
                "auth_method": "consumer",
            }
        )
        creds = parse_stored(raw)
        self.assertEqual(len(creds.access_token), 40)
        self.assertEqual(creds.refresh_token, "r" * 40)
        self.assertIsNotNone(creds.expiry)
        self.assertFalse(creds.expires_within())

    def test_parse_rejects_garbage_and_flat_token(self):
        with self.assertRaises(AntigravityError):
            parse_stored(b"not json")
        flat = parse_stored(json.dumps({"access_token": "x"}))
        self.assertEqual(flat.access_token, "x")

    def test_expiry_in_the_past_triggers_refresh(self):
        class OAuth(BaseHTTPRequestHandler):
            requests: list[str] = []

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                type(self).requests.append(self.rfile.read(length).decode())
                data = json.dumps({"access_token": "fresh", "expires_in": 3600}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        expired = Credentials(
            access_token="old",
            refresh_token="refresh-me",
            expiry=datetime.now(timezone.utc) - timedelta(hours=2),
        )
        with running(OAuth) as (base, _):
            provider = TokenProvider(lambda: expired, oauth_url=base, client_ids=("cid-1",))
            self.assertEqual(provider.token(), "fresh")
        self.assertEqual(len(OAuth.requests), 1)
        self.assertIn("grant_type=refresh_token", OAuth.requests[0])
        self.assertIn("client_id=cid-1", OAuth.requests[0])
        self.assertIn("refresh_token=refresh-me", OAuth.requests[0])

    def test_refresh_without_refresh_token_fails_loudly(self):
        provider = TokenProvider(
            lambda: Credentials(access_token="x", expiry=datetime.now(timezone.utc) - timedelta(hours=1))
        )
        with self.assertRaises(AntigravityError) as ctx:
            provider.token()
        self.assertEqual(ctx.exception.status, 401)


class ToolTranslationTest(unittest.TestCase):
    def test_tool_history_translated(self):
        request = to_gemini_request(
            {
                "model": "m",
                "messages": [
                    {"role": "user", "content": "weather?"},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_abc",
                                "type": "function",
                                "function": {
                                    "name": "get_weather",
                                    "arguments": '{"city": "Bishkek"}',
                                },
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "call_abc", "content": '{"temp": 12}'},
                ],
                "tools": TOOLS,
            }
        )
        contents = request["contents"]
        self.assertEqual([item["role"] for item in contents], ["user", "model", "user"])
        call = contents[1]["parts"][0]["functionCall"]
        self.assertEqual(call["name"], "get_weather")
        self.assertEqual(call["args"], {"city": "Bishkek"})
        response = contents[2]["parts"][0]["functionResponse"]
        self.assertEqual(response["name"], "get_weather")
        self.assertEqual(response["response"], {"temp": 12})
        # Claude models need tool_use.id, mapped from functionCall.id, and the
        # tool_result must reference the same value.
        self.assertRegex(call["id"], r"^[A-Za-z0-9_-]+$")
        self.assertEqual(response["id"], call["id"])

    def test_tool_call_without_id_still_gets_one(self):
        request = to_gemini_request(
            {
                "model": "m",
                "messages": [
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"type": "function", "function": {"name": "get_weather", "arguments": "{}"}}
                        ],
                    }
                ],
                "tools": TOOLS,
            }
        )
        call = request["contents"][0]["parts"][0]["functionCall"]
        self.assertRegex(call["id"], r"^[A-Za-z0-9_-]+$")

    def test_tool_call_without_arguments_still_sends_args(self):
        # Anthropic-format models reject the whole request when a tool_use block
        # has no `input` (`messages.N.content.0.tool_use.input: Field required`),
        # so a call without arguments must still carry `args: {}`.
        for arguments in ("{}", "", None):
            with self.subTest(arguments=arguments):
                function: dict = {"name": "get_weather"}
                if arguments is not None:
                    function["arguments"] = arguments
                request = to_gemini_request(
                    {
                        "model": "m",
                        "messages": [
                            {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [{"type": "function", "function": function}],
                            }
                        ],
                        "tools": TOOLS,
                    }
                )
                call = request["contents"][0]["parts"][0]["functionCall"]
                self.assertEqual(call["args"], {})

    def test_upstream_id_is_short_and_stable(self):
        body = {
            "model": "m",
            "messages": [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_sig_" + "A" * 2048 + ".0123456789ab",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_sig_" + "A" * 2048 + ".0123456789ab",
                 "content": "ok"},
            ],
            "tools": TOOLS,
        }
        first = to_gemini_request(body)
        second = to_gemini_request(body)
        call = first["contents"][0]["parts"][0]["functionCall"]
        self.assertLessEqual(len(call["id"]), 32)
        self.assertEqual(call["id"], second["contents"][0]["parts"][0]["functionCall"]["id"])
        self.assertEqual(first["contents"][1]["parts"][0]["functionResponse"]["id"], call["id"])

    def test_tool_choice_modes(self):
        body = {"model": "m", "messages": [{"role": "user", "content": "x"}], "tools": TOOLS}
        required = to_gemini_request(dict(body, tool_choice="required"))
        self.assertEqual(required["toolConfig"]["functionCallingConfig"], {"mode": "ANY"})
        none = to_gemini_request(dict(body, tool_choice="none"))
        self.assertEqual(none["toolConfig"]["functionCallingConfig"], {"mode": "NONE"})
        named = to_gemini_request(
            dict(body, tool_choice={"type": "function", "function": {"name": "get_weather"}})
        )
        self.assertEqual(
            named["toolConfig"]["functionCallingConfig"],
            {"mode": "ANY", "allowedFunctionNames": ["get_weather"]},
        )

    def test_no_tools_no_tool_config(self):
        request = to_gemini_request({"model": "m", "messages": [{"role": "user", "content": "x"}]})
        self.assertNotIn("tools", request)
        self.assertNotIn("toolConfig", request)


# Sample `agy usage --json` payload (2026-12-10), truncated.
LIMITS_PAYLOAD = {
    "conversation_id": "",
    "status": "SUCCESS",
    "response": "Gemini Models\tWeekly Limit Remaining\t100%\t2026-12-16T16:59:13Z\n",
    "command": {
        "name": "usage",
        "data": {
            "description": "Within each group, models share a weekly limit and a 5-hour limit.",
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": "Models within this group: Gemini 4 Neon, Gemini 4 Hydrogen",
                    "buckets": [
                        {
                            "id": "gemini-weekly",
                            "name": "Weekly Limit Remaining",
                            "description": "You have used some of your weekly limit, it will fully refresh in 6 days.",
                            "window": "weekly",
                            "remaining_fraction": 0.9996923804283142,
                            "reset_time": "2026-12-16T16:59:13Z",
                        },
                        {
                            "id": "gemini-5h",
                            "name": "Five Hour Limit Remaining",
                            "description": "You have used some of your 5-hour limit, it will fully refresh in 2 hours.",
                            "window": "5h",
                            "remaining_fraction": 0.9987697601318359,
                            "reset_time": "2026-12-09T21:59:13Z",
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
                    "buckets": [
                        {
                            "id": "3p-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remaining_fraction": 0.8812974095344543,
                            "reset_time": "2026-12-09T23:31:40Z",
                        },
                        {
                            "id": "3p-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0.9406487345695496,
                            "reset_time": "2026-12-16T18:31:40Z",
                        },
                    ],
                },
            ],
        },
    },
}


class FakeLimitsClient:
    """Offline mock client returning a prebuilt quota payload."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def limits(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class LimitsTest(unittest.TestCase):
    def test_normalize_limits_orders_windows(self):
        limits = normalize_limits(LIMITS_PAYLOAD)
        self.assertEqual(limits["object"], "limits")
        self.assertEqual(limits["status"], "SUCCESS")
        self.assertEqual(
            [group["name"] for group in limits["groups"]],
            ["Gemini Models", "Claude and GPT models"],
        )
        first = limits["groups"][0]
        self.assertEqual([window["window"] for window in first["windows"]], ["5h", "weekly"])
        five = first["windows"][0]
        self.assertEqual(five["remaining_percent"], 99.88)
        self.assertEqual(five["used_percent"], 0.12)
        self.assertEqual(five["reset_at"], "2026-12-09T21:59:13Z")
        weekly = first["windows"][1]
        self.assertEqual(weekly["remaining_percent"], 99.97)
        self.assertEqual(weekly["used_percent"], 0.03)
        self.assertEqual(
            [window["window"] for window in limits["groups"][1]["windows"]], ["5h", "weekly"]
        )
        self.assertEqual(limits["groups"][1]["windows"][0]["used_percent"], 11.87)
        self.assertIn("note", limits)

    def test_normalize_limits_skips_entries_without_fraction(self):
        payload = {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Group",
                            "buckets": [
                                {"name": "credits", "remaining_amount": 10},
                                {"window": "5h", "name": "Five Hour", "remaining_fraction": 1.0},
                            ],
                        }
                    ]
                }
            },
        }
        windows = normalize_limits(payload)["groups"][0]["windows"]
        self.assertEqual([window["window"] for window in windows], ["5h"])

    def test_normalize_limits_handles_empty_payload(self):
        limits = normalize_limits({"status": "SUCCESS"})
        self.assertEqual(limits["groups"], [])


class LimitsEndpointTest(unittest.TestCase):
    def serve(self, client):
        server = make_server(
            "127.0.0.1", 0, Config(antigravity=True, antigravity_client=client)
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_limits_endpoint_returns_groups_and_caches(self):
        client = FakeLimitsClient(result=normalize_limits(LIMITS_PAYLOAD))
        base = self.serve(client)
        with urllib.request.urlopen(base + "/v1/limits", timeout=10) as response:
            self.assertEqual(response.status, 200)
            payload = json.loads(response.read())
        self.assertEqual(payload["object"], "limits")
        self.assertEqual(payload["groups"][0]["windows"][0]["window"], "5h")
        # a second request within TTL does not re-invoke `agy`
        with urllib.request.urlopen(base + "/v1/limits", timeout=10) as response:
            json.loads(response.read())
        self.assertEqual(client.calls, 1)

    def test_limits_endpoint_reports_upstream_error(self):
        client = FakeLimitsClient(error=AntigravityError("quota unavailable", status=503))
        base = self.serve(client)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(base + "/v1/limits", timeout=10)
        self.assertEqual(ctx.exception.code, 503)
        body = json.loads(ctx.exception.read())
        self.assertEqual(body["error"]["code"], "upstream_error")


class FakeCatalogClient:
    """Offline mock client returning a prebuilt model catalog."""

    def __init__(self, models):
        self._models = models
        self.calls = 0

    def models(self):
        self.calls += 1
        return list(self._models)


class CliModelsTest(unittest.TestCase):
    def test_parse_cli_models_reads_tab_lines(self):
        text = (
            "Fetching available models...\n"
            "gemini-4-neon-high\tGemini 4 Neon (High)\n"
            "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
            "\n"
            "not a model line\n"
        )
        models = parse_cli_models(text)
        self.assertEqual([model.id for model in models], ["gemini-4-neon-high", "gemini-4-neon-low"])
        self.assertEqual(models[0].display_name, "Gemini 4 Neon (High)")

    def test_merge_models_keeps_live_entry_and_appends_cli_only(self):
        live = [ModelInfo("claude-opus-5-5-high", "Claude Opus 5.5 (High)")]
        cli = [
            ModelInfo("gemini-4-neon-high", "Gemini 4 Neon (High)"),
            ModelInfo("claude-opus-5-5-high", "Claude Opus 5.5 (High)"),
        ]
        merged = merge_models(live, cli)
        self.assertEqual([model.id for model in merged], ["claude-opus-5-5-high", "gemini-4-neon-high"])


class ModelsEndpointMergeTest(unittest.TestCase):
    """`/v1/models` combines the server catalog and the CLI model list."""

    def serve(self, client, cli_models):
        config = Config(antigravity=True, antigravity_client=client, cli_models=cli_models)
        server = make_server("127.0.0.1", 0, config)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_cli_models_fill_gaps_in_live_catalog(self):
        client = FakeCatalogClient([ModelInfo("claude-opus-5-5-high", "Claude Opus 5.5 (High)")])
        cli = [ModelInfo("gemini-4-neon-high", "Gemini 4 Neon (High)")]
        base = self.serve(client, lambda: cli)
        with urllib.request.urlopen(base + "/v1/models", timeout=10) as response:
            self.assertEqual(response.status, 200)
            payload = json.loads(response.read())
        self.assertEqual([item["id"] for item in payload["data"]], ["claude-opus-5-5", "gemini-4-neon"])
        self.assertEqual(payload["data"][1]["display_name"], "Gemini 4 Neon")

        with urllib.request.urlopen(base + "/v1/models", timeout=10) as response:
            json.loads(response.read())
        self.assertEqual(client.calls, 1)  # second request served from cache


class ParsingTest(unittest.TestCase):
    def test_usage_maps_thoughts_to_reasoning(self):
        usage = usage_from({"usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 6,
                                              "thoughtsTokenCount": 2, "totalTokenCount": 12}})
        self.assertEqual(usage, {"prompt_tokens": 4, "completion_tokens": 8, "total_tokens": 12,
                                 "completion_tokens_details": {"reasoning_tokens": 2}})

    def test_usage_reports_cached_tokens(self):
        usage = usage_from({"usageMetadata": {"promptTokenCount": 12000,
                                              "candidatesTokenCount": 4,
                                              "cachedContentTokenCount": 11500,
                                              "totalTokenCount": 12004}})
        self.assertEqual(usage["prompt_tokens_details"], {"cached_tokens": 11500})
        self.assertNotIn("completion_tokens_details", usage)

    def test_usage_without_cache_field_has_no_details(self):
        usage = usage_from({"usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1}})
        self.assertNotIn("prompt_tokens_details", usage)

    def test_parse_models_handles_list_and_dict(self):
        self.assertEqual(parse_models({"models": [{"id": "m1"}]})[0].id, "m1")
        self.assertEqual(parse_models({"models": {"m2": {"displayName": "M 2"}}})[0].display_name, "M 2")
        self.assertEqual(parse_models({}), [])

    def test_empty_messages_rejected(self):
        with self.assertRaises(AntigravityError):
            to_gemini_request({"model": "m", "messages": []})

    def test_split_effort_suffix(self):
        self.assertEqual(split_effort_suffix("claude-opus-5-5-high"), ("claude-opus-5-5", "high"))
        self.assertEqual(split_effort_suffix("gemini-4-neon-xhigh"), ("gemini-4-neon", "xhigh"))
        self.assertEqual(split_effort_suffix("gemini-flash-latest"), ("gemini-flash-latest", None))

    def test_resolve_model_id_uses_effort(self):
        available = ["claude-opus-5-5-high", "gemini-4-hydrogen-low", "gemini-4-hydrogen-medium"]
        self.assertEqual(
            resolve_model_id("claude-opus-5-5", "high", available), "claude-opus-5-5-high"
        )
        self.assertEqual(
            resolve_model_id("gemini-4-hydrogen", None, available), "gemini-4-hydrogen-medium"
        )
        # no `xhigh` for this model — fall back to `medium`
        self.assertEqual(
            resolve_model_id("gemini-4-hydrogen", "xhigh", available), "gemini-4-hydrogen-medium"
        )
        # explicit client suffix is preserved
        self.assertEqual(
            resolve_model_id("gemini-4-hydrogen-low", "high", available), "gemini-4-hydrogen-low"
        )
        self.assertEqual(resolve_model_id("nope", "high", available), "nope")

    def test_collapse_models_keeps_one_entry_per_model(self):
        collapsed = collapse_models(
            [
                ModelInfo("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)"),
                ModelInfo("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
                ModelInfo("claude-opus-5-5-max", "Claude Opus 5.5 (Max)"),
            ]
        )
        self.assertEqual([item.id for item in collapsed], ["gemini-4-hydrogen", "claude-opus-5-5"])
        self.assertEqual(
            [item.display_name for item in collapsed], ["Gemini 4 Hydrogen", "Claude Opus 5.5"]
        )

    def test_sanitize_schema_drops_unsupported_keys(self):
        schema = sanitize_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "city": {"type": "string", "description": "city name"},
                    "days": {"type": ["integer", "null"], "default": 1},
                },
                "required": ["city"],
            }
        )
        self.assertEqual(schema["type"], "OBJECT")
        self.assertNotIn("additionalProperties", schema)
        self.assertEqual(schema["properties"]["city"], {"type": "STRING", "description": "city name"})
        self.assertTrue(schema["properties"]["days"]["nullable"])
        self.assertNotIn("default", schema["properties"]["days"])
        self.assertEqual(schema["required"], ["city"])

    def test_text_fallback_ignores_foreign_json(self):
        text = '{"name": "delete_all", "arguments": {}}'
        calls, rest = tool_calls_from_text(text, {"get_weather"})
        self.assertEqual(calls, [])
        self.assertEqual(rest, text)

    def test_text_fallback_reads_fenced_block(self):
        text = '```json\n{"name": "get_weather", "arguments": {"city": "Osh"}}\n```'
        calls, rest = tool_calls_from_text(text, {"get_weather"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "get_weather")
        self.assertEqual(json.loads(calls[0]["arguments"]), {"city": "Osh"})
        self.assertEqual(rest, "")

    def test_signature_travels_in_call_id(self):
        payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {"name": "get_weather", "args": {"city": "X"}},
                                "thoughtSignature": "c2lnbmF0dXJl",
                            }
                        ]
                    }
                }
            ]
        }
        call = make_tool_call(extract_tool_calls(payload)[0])
        self.assertTrue(call["id"].startswith("call_sig_"))
        request = to_gemini_request(
            {
                "model": "m",
                "messages": [{"role": "assistant", "content": None, "tool_calls": [call]}],
                "tools": TOOLS,
            }
        )
        part = request["contents"][0]["parts"][0]
        self.assertEqual(part["thoughtSignature"], "c2lnbmF0dXJl")
        self.assertLessEqual(len(part["functionCall"]["id"]), 32)


if __name__ == "__main__":
    unittest.main()

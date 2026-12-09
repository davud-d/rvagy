"""Проверки моста к Antigravity: токен, модели, ответ, стриминг.

Живой API не вызывается: upstream и oauth поднимаются локально.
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
    TokenProvider,
    extract_tool_calls,
    make_tool_call,
    parse_models,
    parse_stored,
    sanitize_schema,
    to_gemini_request,
    tool_calls_from_text,
    usage_from,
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
        "messages": [{"role": "user", "content": "привет"}]}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Погода в городе",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "город"}},
                "required": ["city"],
                "additionalProperties": False,
            },
        },
    }
]


def wants_text_tool(request: dict) -> bool:
    return "TEXT_TOOL" in json.dumps(request, ensure_ascii=False)


class FakeCloudCode(BaseHTTPRequestHandler):
    """Подменяет v1internal: тот же конверт, что у настоящего API."""

    protocol_version = "HTTP/1.1"
    calls: list[dict] = []

    def log_message(self, *args):  # тишина в выводе тестов
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) or b"{}"
        body = json.loads(raw)
        type(self).calls.append(
            {"path": self.path, "body": body, "auth": self.headers.get("authorization", "")}
        )
        path = self.path.split("?", 1)[0]
        if path.endswith(":loadCodeAssist"):
            return self._json(200, {"cloudaicompanionProject": "proj-42",
                                    "currentTier": {"name": "free"}})
        if path.endswith(":fetchAvailableModels"):
            return self._json(200, {"models": {
                "gemini-4-hydrogen-medium": {"displayName": "Gemini 4 Hydrogen (Medium)"},
                "claude-opus-5-5-max": {"displayName": "Claude Opus 5.5 (Max)"},
            }})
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
                "candidates": [{"content": {"parts": [{"text": "привет"}, {"text": "!"}]},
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
                {"response": {"candidates": [{"content": {"parts": [{"text": "при"}]}}],
                              "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 1,
                                                "totalTokenCount": 12}}},
                {"response": {"candidates": [{"content": {"parts": [{"text": "вет"}]}}]}},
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
        self.assertEqual([model.id for model in models],
                         ["gemini-4-hydrogen-medium", "claude-opus-5-5-max"])
        self.assertEqual(models[0].display_name, "Gemini 4 Hydrogen (Medium)")
        paths = [call["path"] for call in FakeCloudCode.calls]
        self.assertTrue(paths[0].endswith(":loadCodeAssist"))
        self.assertEqual(FakeCloudCode.calls[1]["body"]["project"], "proj-42")

    def test_generate_sends_gemini_request(self):
        with running(FakeCloudCode) as (base, _):
            client = AntigravityClient(FakeTokens(), base=base, project="proj-42")
            payload = client.generate(
                "claude-opus-5-5-max",
                to_gemini_request(
                    {
                        "model": "claude-opus-5-5-max",
                        "messages": [
                            {"role": "system", "content": "будь краток"},
                            {"role": "user", "content": "привет"},
                            {"role": "assistant", "content": "здравствуй"},
                            {"role": "user", "content": "ещё"},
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
        self.assertEqual(request["systemInstruction"]["parts"][0]["text"], "будь краток")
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
        self.assertEqual(len(models), 2)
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
    """Сервер целиком: /v1/models и /v1/chat/completions на подменённом upstream."""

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
        status, headers, body = self.request("/v1/models")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        ids = [item["id"] for item in payload["data"]]
        self.assertEqual(ids, ["gemini-4-hydrogen-medium", "claude-opus-5-5-max"])
        self.assertEqual(payload["data"][0]["display_name"], "Gemini 4 Hydrogen (Medium)")

    def test_single_model_and_unknown_model(self):
        status, _, body = self.request("/v1/models/gemini-4-hydrogen-medium")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["display_name"], "Gemini 4 Hydrogen (Medium)")

        status, _, body = self.request("/v1/models/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "model_not_found")

    def test_chat_completion_shape_and_usage(self):
        status, headers, body = self.request("/v1/chat/completions", CHAT, method="POST")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["object"], "chat.completion")
        self.assertEqual(payload["choices"][0]["message"]["content"], "привет!")
        self.assertEqual(payload["choices"][0]["finish_reason"], "stop")
        usage = payload["usage"]
        self.assertEqual(usage["prompt_tokens"], 11)
        self.assertEqual(usage["completion_tokens"], 8)
        self.assertEqual(usage["total_tokens"], 19)
        self.assertEqual(usage["completion_tokens_details"]["reasoning_tokens"], 3)
        self.assertEqual(headers["openai-model"], "gemini-4-hydrogen-medium")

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
        self.assertEqual(text, "привет!")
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

    def test_text_tool_call_becomes_native(self):
        body = dict(CHAT, messages=[{"role": "user", "content": "TEXT_TOOL: погода?"}], tools=TOOLS)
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
        body = dict(
            CHAT,
            messages=[{"role": "user", "content": "TEXT_TOOL: погода?"}],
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
                    {"role": "user", "content": "погода?"},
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
        self.assertEqual(call, {"name": "get_weather", "args": {"city": "Bishkek"}})
        response = contents[2]["parts"][0]["functionResponse"]
        self.assertEqual(response["name"], "get_weather")
        self.assertEqual(response["response"], {"temp": 12})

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

    def test_sanitize_schema_drops_unsupported_keys(self):
        schema = sanitize_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "city": {"type": "string", "description": "город"},
                    "days": {"type": ["integer", "null"], "default": 1},
                },
                "required": ["city"],
            }
        )
        self.assertEqual(schema["type"], "OBJECT")
        self.assertNotIn("additionalProperties", schema)
        self.assertEqual(schema["properties"]["city"], {"type": "STRING", "description": "город"})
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


if __name__ == "__main__":
    unittest.main()

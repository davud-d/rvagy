"""Tests for openai_proxy: response shape, usage, rate limits, streaming, auth."""

import json
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager

from openai_proxy.server import Config, make_server


@contextmanager
def serve(**overrides):
    config = Config(**overrides)
    server = make_server("127.0.0.1", 0, config)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(base, path, payload=None, *, method="GET", headers=None, raw=None):
    if raw is not None:
        data = raw
    elif payload is not None:
        data = json.dumps(payload).encode()
    else:
        data = None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return (
                response.status,
                {key.lower(): value for key, value in response.headers.items()},
                response.read(),
            )
    except urllib.error.HTTPError as exc:
        return exc.code, {key.lower(): value for key, value in exc.headers.items()}, exc.read()


CHAT = {"model": "claude-opus-5-5", "messages": [{"role": "user", "content": "hello"}]}

# Same key used in server config and request Authorization header.
API_KEY = "sk-proxy-test-0123456789"


class ModelsTest(unittest.TestCase):
    def test_list_models(self):
        with serve() as base:
            status, _, body = request(base, "/v1/models")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["object"], "list")
        ids = {model["id"] for model in payload["data"]}
        self.assertIn("claude-opus-5-5", ids)
        self.assertIn("gemini-4-hydrogen", ids)
        for model in payload["data"]:
            self.assertIn(model["owned_by"], {"anthropic", "google"})
        for model in payload["data"]:
            self.assertEqual(model["object"], "model")

    def test_single_model(self):
        with serve() as base:
            status, _, body = request(base, "/v1/models/gemini-4-neon")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["id"], "gemini-4-neon")

    def test_unknown_model(self):
        with serve() as base:
            status, _, body = request(base, "/v1/models/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "model_not_found")


class ChatTest(unittest.TestCase):
    def test_completion_shape_and_usage(self):
        with serve() as base:
            status, headers, body = request(base, "/v1/chat/completions", CHAT, method="POST")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["object"], "chat.completion")
        self.assertTrue(payload["id"].startswith("chatcmpl-"))
        self.assertEqual(payload["model"], "claude-opus-5-5")
        choice = payload["choices"][0]
        self.assertEqual(choice["message"]["role"], "assistant")
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertIn("[mock:claude-opus-5-5]", choice["message"]["content"])
        usage = payload["usage"]
        self.assertEqual(
            usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"]
        )
        self.assertGreater(usage["prompt_tokens"], 0)
        for name in (
            "x-request-id",
            "openai-model",
            "x-ratelimit-limit-requests",
            "x-ratelimit-remaining-requests",
            "x-ratelimit-limit-tokens",
            "x-ratelimit-remaining-tokens",
        ):
            self.assertIn(name, headers)
        self.assertEqual(headers["openai-model"], "claude-opus-5-5")

    def test_prompt_tokens_grow_with_message(self):
        with serve() as base:
            _, _, short_body = request(base, "/v1/chat/completions", CHAT, method="POST")
            long_chat = {
                "model": "claude-opus-5-5",
                "messages": [{"role": "user", "content": "hello " * 200}],
            }
            _, _, long_body = request(base, "/v1/chat/completions", long_chat, method="POST")
        short = json.loads(short_body)["usage"]["prompt_tokens"]
        long = json.loads(long_body)["usage"]["prompt_tokens"]
        self.assertGreater(long, short)

    def test_effort_controls_reasoning_tokens(self):
        with serve() as base:
            payload = dict(CHAT, reasoning_effort="low")
            _, _, low_body = request(base, "/v1/chat/completions", payload, method="POST")
            payload = dict(CHAT, reasoning_effort="high")
            _, _, high_body = request(base, "/v1/chat/completions", payload, method="POST")
        low = json.loads(low_body)["usage"]["completion_tokens_details"]["reasoning_tokens"]
        high = json.loads(high_body)["usage"]["completion_tokens_details"]["reasoning_tokens"]
        self.assertGreater(low, 0)
        self.assertGreater(high, low)

    def test_unsupported_effort(self):
        payload = {
            "model": "claude-opus-5-5",
            "messages": [{"role": "user", "content": "hi"}],
            "reasoning_effort": "minimal",
        }
        with serve() as base:
            status, _, body = request(base, "/v1/chat/completions", payload, method="POST")
        self.assertEqual(status, 400)
        error = json.loads(body)["error"]
        self.assertEqual(error["code"], "unsupported_value")
        self.assertEqual(error["param"], "reasoning_effort")

    def test_unknown_model_in_chat(self):
        payload = {"model": "nope", "messages": [{"role": "user", "content": "hi"}]}
        with serve() as base:
            status, _, body = request(base, "/v1/chat/completions", payload, method="POST")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "model_not_found")

    def test_bad_json(self):
        with serve() as base:
            status, _, body = request(
                base, "/v1/chat/completions", raw=b"{", method="POST"
            )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_json")

    def test_streaming_sse(self):
        payload = dict(CHAT, stream=True, stream_options={"include_usage": True})
        with serve() as base:
            req = urllib.request.Request(
                base + "/v1/chat/completions",
                data=json.dumps(payload).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("text/event-stream", response.headers["content-type"])
                events = []
                done = False
                for raw_line in response:
                    line = raw_line.decode().strip()
                    if not line.startswith("data: "):
                        continue
                    data = line[len("data: ") :]
                    if data == "[DONE]":
                        done = True
                        break
                    events.append(json.loads(data))
        self.assertTrue(done)
        self.assertEqual(events[0]["object"], "chat.completion.chunk")
        self.assertEqual(events[0]["choices"][0]["delta"]["role"], "assistant")
        text = "".join(
            event["choices"][0]["delta"].get("content", "") for event in events if event["choices"]
        )
        self.assertIn("[mock:claude-opus-5-5]", text)
        self.assertEqual(events[-2]["choices"][0]["finish_reason"], "stop")
        usage = events[-1]["usage"]
        self.assertEqual(usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"])


class LimitsTest(unittest.TestCase):
    def test_remaining_requests_decrease(self):
        with serve() as base:
            _, first, _ = request(base, "/v1/chat/completions", CHAT, method="POST")
            _, second, _ = request(base, "/v1/chat/completions", CHAT, method="POST")
        self.assertEqual(
            int(first["x-ratelimit-remaining-requests"]) - 1,
            int(second["x-ratelimit-remaining-requests"]),
        )

    def test_rate_limit_429(self):
        with serve(rpm_scale=0.004, tpm_scale=100.0) as base:
            for _ in range(2):
                status, headers, _ = request(base, "/v1/chat/completions", CHAT, method="POST")
                self.assertEqual(status, 200)
            self.assertEqual(headers["x-ratelimit-remaining-requests"], "0")
            status, headers, body = request(base, "/v1/chat/completions", CHAT, method="POST")
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body)["error"]["code"], "rate_limit_exceeded")
        self.assertIn("retry-after", headers)

    def test_mock_limits_endpoint(self):
        with serve() as base:
            request(base, "/v1/chat/completions", CHAT, method="POST")
            status, _, body = request(base, "/mock/limits")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["mode"], "mock")
        self.assertEqual(payload["requests_served"], 1)
        opus = payload["models"]["claude-opus-5-5"]
        self.assertEqual(opus["remaining_requests"], opus["limit_requests"] - 1)


class AuthTest(unittest.TestCase):
    def test_api_key_required(self):
        with serve(api_key=API_KEY) as base:
            status, _, body = request(base, "/v1/models")
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(body)["error"]["code"], "invalid_api_key")

            status, _, _ = request(
                base, "/v1/models", headers={"Authorization": "Bearer sk-proxy-wrong-key"}
            )
            self.assertEqual(status, 401)

            status, _, _ = request(
                base, "/v1/models", headers={"Authorization": f"Bearer {API_KEY}"}
            )
            self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()

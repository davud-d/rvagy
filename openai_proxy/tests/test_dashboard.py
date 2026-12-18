"""Tests for the request journal and the dashboard endpoints."""

import json
import os
import tempfile
import time
import unittest

from openai_proxy.request_log import RequestLog, usage_summary
from openai_proxy.tests.test_server import API_KEY, CHAT, request, serve


def make_record(identifier, prompt_text, *, model="claude-opus-5-5", status="ok", **usage):
    values = {"prompt": 0, "completion": 0, "total": 0, "cached": None, "reasoning": 0}
    values.update(usage)
    return {
        "id": identifier,
        "time": time.time(),
        "mode": "mock",
        "model": model,
        "requested_model": model,
        "effort": "medium",
        "status": status,
        "stream": False,
        "latency_ms": 12,
        "messages": 2,
        "tools": 0,
        "usage": values,
        "request": {"system": "system prompt", "user": "user prompt", "prompt": prompt_text},
        "response": {"text": "answer " + identifier, "reasoning": "", "tool_calls": []},
        "error": None,
    }


class JournalTest(unittest.TestCase):
    def test_token_breakdown_tracks_prefix_and_reported_cache(self):
        log = RequestLog()
        first = log.add(
            make_record("a", "system: one\nuser: hello", prompt=100, completion=10, total=110)
        )
        self.assertIsNone(first["tokens"]["cached"])
        self.assertEqual(first["tokens"]["matched"], 0)
        self.assertEqual(first["tokens"]["new"], 100)
        self.assertEqual(first["tokens"]["cache_source"], "estimated")

        second = log.add(
            make_record("b", "system: one\nuser: hello again", prompt=120, completion=8, total=128)
        )
        self.assertGreater(second["tokens"]["matched"], 0)
        self.assertEqual(second["tokens"]["cache_source"], "estimated")
        self.assertEqual(second["tokens"]["new"], 120 - second["tokens"]["reused"])

        third = log.add(
            make_record(
                "c",
                "system: one\nuser: hello again",
                prompt=50,
                completion=5,
                total=55,
                cached=30,
            )
        )
        self.assertEqual(third["tokens"]["cached"], 30)
        self.assertEqual(third["tokens"]["reused"], 30)
        self.assertEqual(third["tokens"]["new"], 20)
        self.assertEqual(third["tokens"]["cache_source"], "reported")

    def test_summary_aggregates_today(self):
        log = RequestLog()
        log.add(make_record("a", "p1", prompt=100, completion=20, total=120))
        log.add(make_record("b", "p2", prompt=50, completion=5, total=55, cached=30))
        summary = log.summary()
        self.assertEqual(summary["today"]["requests"], 2)
        self.assertEqual(summary["today"]["ok"], 2)
        self.assertEqual(summary["today"]["prompt"], 150)
        self.assertEqual(summary["today"]["completion"], 25)
        self.assertEqual(summary["today"]["cached"], 30)
        self.assertEqual(len(summary["days"]), 14)
        self.assertEqual(summary["days"][-1]["date"], summary["today"]["date"])
        self.assertEqual(summary["days"][-1]["total"], 175)
        self.assertEqual(summary["requests_total"], 2)

    def test_file_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "requests.jsonl")
            log = RequestLog(path, include_content=True)
            log.add(
                make_record(
                    "a",
                    "prompt text",
                    prompt=100,
                    completion=10,
                    total=110,
                    model="gemini-4-neon",
                )
            )
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

            reloaded = RequestLog(path, include_content=True)
            records, total = reloaded.list_records()
            self.assertEqual(total, 1)
            self.assertEqual(records[0]["id"], "a")
            self.assertEqual(records[0]["model"], "gemini-4-neon")
            full = reloaded.get("a")
            self.assertEqual(full["tokens"]["prompt"], 100)
            self.assertEqual(full["request"]["user"], "user prompt")
            self.assertEqual(reloaded.summary()["today"]["total"], 110)

    def test_filters_and_search(self):
        log = RequestLog(include_content=True)
        log.add(make_record("a", "p1", prompt=10, completion=1, total=11))
        failed = make_record(
            "b", "p2", prompt=10, completion=1, total=11, model="gemini-4-neon", status="error"
        )
        failed["error"] = {"message": "no valid license", "code": "upstream_error", "status": 403}
        log.add(failed)

        records, total = log.list_records(status="error")
        self.assertEqual((total, records[0]["id"]), (1, "b"))
        records, total = log.list_records(model="gemini-4-neon")
        self.assertEqual((total, records[0]["model"]), (1, "gemini-4-neon"))
        records, total = log.list_records(query="license")
        self.assertEqual((total, records[0]["id"]), (1, "b"))
        records, total = log.list_records(query="nothing-here")
        self.assertEqual((total, records), (0, []))

    def test_usage_summary_maps_details(self):
        usage = {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
            "prompt_tokens_details": {"cached_tokens": 6},
            "completion_tokens_details": {"reasoning_tokens": 2},
        }
        self.assertEqual(
            usage_summary(usage),
            {"prompt": 10, "completion": 4, "total": 14, "cached": 6, "reasoning": 2},
        )
        self.assertIsNone(usage_summary({})["cached"])
        self.assertEqual(usage_summary({"prompt_tokens": 3, "completion_tokens": 2})["total"], 5)


class DashboardServerTest(unittest.TestCase):
    def test_dashboard_page(self):
        with serve() as base:
            status, headers, body = request(base, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn(b"<!doctype html>", body.lower())
        self.assertIn(b"rvagy", body)

    def test_dashboard_assets(self):
        with serve() as base:
            for route in ("/", "/dashboard", "/dashboard/"):
                status, _, page = request(base, route)
                self.assertEqual(status, 200)
                self.assertIn(b'/dashboard/dashboard.css', page)
                self.assertIn(b'/dashboard/dashboard.js', page)
            for suffix, mime in (("css", "text/css"), ("js", "text/javascript")):
                status, headers, body = request(base, "/dashboard/dashboard." + suffix)
                self.assertEqual(status, 200)
                self.assertIn(mime, headers["content-type"])
                self.assertTrue(body.strip())

    def test_overview_and_detail(self):
        with serve(log_content=True) as base:
            request(base, "/v1/chat/completions", CHAT, method="POST")
            with_system = {
                "model": "claude-opus-5-5",
                "messages": [
                    {"role": "system", "content": "be brief"},
                    {"role": "user", "content": "hello there"},
                ],
            }
            request(base, "/v1/chat/completions", with_system, method="POST")
            status, _, body = request(base, "/dashboard/api/overview")
            self.assertEqual(status, 200)
            overview = json.loads(body)
            self.assertEqual(overview["object"], "overview")
            self.assertEqual(overview["mode"], "mock")
            self.assertEqual(overview["total"], 2)
            self.assertEqual(len(overview["data"]), 2)
            self.assertEqual(overview["data"][0]["requested_model"], "claude-opus-5-5")
            self.assertGreater(overview["data"][0]["tokens"]["prompt"], 0)
            self.assertEqual(overview["summary"]["today"]["requests"], 2)

            request_id = overview["data"][0]["id"]
            status, _, detail_body = request(base, f"/dashboard/api/requests/{request_id}")
            self.assertEqual(status, 200)
            detail = json.loads(detail_body)["data"]

        self.assertEqual(detail["request"]["system"], "be brief")
        self.assertEqual(detail["request"]["user"], "hello there")
        self.assertIn("[mock:claude-opus-5-5]", detail["response"]["text"])
        self.assertEqual(detail["status"], "ok")

    def test_streaming_request_is_journaled(self):
        payload = dict(CHAT, stream=True, stream_options={"include_usage": True})
        with serve() as base:
            status, _, _ = request(base, "/v1/chat/completions", payload, method="POST")
            self.assertEqual(status, 200)
            _, _, body = request(base, "/dashboard/api/overview")
        overview = json.loads(body)
        self.assertEqual(overview["total"], 1)
        self.assertTrue(overview["data"][0]["stream"])
        self.assertGreater(overview["data"][0]["tokens"]["total"], 0)

    def test_unknown_request(self):
        with serve() as base:
            status, _, body = request(base, "/dashboard/api/requests/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "not_found")

    def test_limits_without_bridge(self):
        with serve() as base:
            status, _, body = request(base, "/dashboard/api/limits")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["groups"], [])

    def test_search_filter_in_api(self):
        with serve(log_content=True) as base:
            request(base, "/v1/chat/completions", CHAT, method="POST")
            _, _, body = request(base, "/dashboard/api/overview?q=hello")
            matched = json.loads(body)
            _, _, missing_body = request(base, "/dashboard/api/overview?q=absent")
            missing = json.loads(missing_body)
        self.assertEqual(matched["total"], 1)
        self.assertEqual(missing["total"], 0)


class DashboardAuthTest(unittest.TestCase):
    def test_page_is_open_but_data_needs_key(self):
        with serve(api_key=API_KEY) as base:
            status, _, _ = request(base, "/")
            self.assertEqual(status, 200)

            status, _, _ = request(base, "/dashboard/api/overview")
            self.assertEqual(status, 401)

            status, _, _ = request(
                base,
                "/dashboard/api/overview",
                headers={"Authorization": f"Bearer {API_KEY}"},
            )
            self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()

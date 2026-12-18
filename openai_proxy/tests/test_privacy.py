"""Privacy and persistence tests using only temporary journal files."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from openai_proxy import request_log as journal


MARKER = "private journal content"


def record(identifier):
    return {
        "id": identifier, "time": time.time(), "status": "error", "model": "demo",
        "usage": {"prompt": 100, "completion": 8},
        "request": {"user": MARKER, "prompt": MARKER, "system": MARKER},
        "response": {"text": MARKER, "reasoning": MARKER,
                     "tool_calls": [{"name": MARKER, "arguments": MARKER}]},
        "error": {"message": MARKER, "code": MARKER, "status": 400},
    }


class PrivacyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "requests.jsonl"

    def test_default_hides_content_and_keeps_prefix_estimate(self):
        log = journal.RequestLog(str(self.path))
        original = record("a")
        first = log.add(original)
        second = log.add(record("b"))
        self.assertEqual(original["request"]["prompt"], MARKER)
        self.assertEqual(first["tokens"]["matched"], 0)
        self.assertGreater(second["tokens"]["reused"], 0)
        self.assertNotIn(MARKER, repr(vars(log)))
        self.assertNotIn(MARKER, self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        for instance in (log, journal.RequestLog(str(self.path))):
            self.assertNotIn(MARKER, repr(instance.get("a")))
            self.assertEqual(instance.list_records(query=MARKER), ([], 0))
            self.assertEqual(instance.summary()["today"]["total"], 216)

    def test_legacy_content_is_hidden_but_not_migrated(self):
        legacy = record("old")
        legacy["preview"] = MARKER
        legacy["usage"]["extra"] = MARKER
        raw = json.dumps(legacy) + "\n"
        self.path.write_text(raw)
        self.path.chmod(0o644)
        log = journal.RequestLog(str(self.path))
        self.assertNotIn(MARKER, repr(vars(log)))
        self.assertEqual(self.path.read_text(), raw)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with patch.object(journal, "FILE_RECORDS", 2):
            log.add(record("new"))
            log.add(dict(record("expired"), time=time.time() - 40 * 86400))
        self.assertTrue(self.path.read_text().startswith(raw))
        self.assertNotIn("expired", self.path.read_text())
        opted_in = journal.RequestLog(str(self.path), include_content=True)
        self.assertEqual(opted_in.get("old")["request"]["prompt"], MARKER)
        self.assertNotIn(MARKER, repr(opted_in.get("new")))

    def test_tool_argument_budget_on_add_and_reload(self):
        data = record("a")
        data["response"]["tool_calls"] = [{"name": "test", "arguments": MARKER * 500}] * 40
        log = journal.RequestLog(str(self.path), include_content=True)
        stored = log.add(data)
        self.path.write_text(json.dumps(data) + "\n")
        loaded = journal.RequestLog(str(self.path), include_content=True).get("a")
        for row in (stored, loaded):
            calls = row["response"]["tool_calls"]
            self.assertLessEqual(len(calls), journal.MAX_TOOL_CALLS)
            self.assertLessEqual(sum(len(c["arguments"]) for c in calls), journal.MAX_TOOL_ARGUMENT_CHARS)
            self.assertIn(MARKER, calls[0]["arguments"])

    @patch.object(journal, "FILE_RECORDS", 2)
    def test_live_compaction_and_startup_cap(self):
        self.path.write_text("".join(json.dumps(record(str(i))) + "\n" for i in range(10)))
        log = journal.RequestLog(str(self.path))
        self.assertEqual(log.summary()["requests_total"], 2)
        self.assertIsNone(log.get("7"))
        log.add(record("10"))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([row["id"] for row in rows], ["9", "10"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(log.summary()["requests_total"], 3)

    def test_append_after_unterminated_legacy_row(self):
        self.path.write_text(json.dumps(record("old")))
        journal.RequestLog(str(self.path)).add(record("new"))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([row["id"] for row in rows], ["old", "new"])

    def test_huge_legacy_line_is_skipped_but_preserved(self):
        huge = dict(record("large"), extra="x" * journal.MAX_LINE_BYTES)
        raw = json.dumps(huge) + "\n" + json.dumps(record("small")) + "\n"
        self.path.write_text(raw)
        log = journal.RequestLog(str(self.path))
        self.assertIsNone(log.get("large"))
        self.assertIsNotNone(log.get("small"))
        self.assertEqual(self.path.read_text(), raw)

    def test_failed_replace_leaves_original_and_no_temporary(self):
        raw = json.dumps(dict(record("expired"), time=1)) + "\n"
        self.path.write_text(raw)

        def fail(source, target):
            self.assertEqual(os.stat(source).st_mode & 0o777, 0o600)
            raise OSError("test failure")

        with patch.object(os, "replace", side_effect=fail) as replace, patch.object(journal, "_warn"):
            journal.RequestLog(str(self.path))
        replace.assert_called_once()
        self.assertEqual(self.path.read_text(), raw)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "requires no-follow open")
    def test_symlink_is_not_followed(self):
        target = self.path.with_suffix(".target")
        target.write_text("untouched")
        self.path.symlink_to(target)
        with patch.object(journal, "_warn"):
            journal.RequestLog(str(self.path)).add(record("a"))
        self.assertEqual(target.read_text(), "untouched")

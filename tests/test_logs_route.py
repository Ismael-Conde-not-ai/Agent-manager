"""Phase 6 step 6: startup summary and a filterable logs route (O9, O10)."""

from api_test_support import TEST_API_KEY, make_client  # noqa: I001

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from api import log_reader
from api.log_reader import read_entries
from api.server import app

LINES = [
    "2026-03-14 23:41:45,694 - an old line without level or ids",
    "2026-11-30T10:00:00.000Z INFO agent.http [req=r1 wf=-] GET / 200 3ms",
    "2026-11-30T10:00:01.000Z ERROR agent.http [req=r2 wf=-] Unexpected error e1 on GET /x",
    "  | Traceback (most recent call last):",
    "  | RuntimeError: boom — señal",
    "2026-11-30T10:00:02.000Z INFO agent.orchestrator [req=r3 wf=w9] [ORCHESTRATOR] Goal achieved",
    "2026-11-30T10:00:03.000Z WARNING agent.llm [req=r3 wf=w9] LLM call gemini failed",
    json.dumps({"time": "2026-11-30T10:00:04.000Z", "level": "ERROR", "logger": "agent.x",
                "request_id": "r4", "workflow_id": None, "message": "json line"}),
]


class LogFileCase(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "agent.log"
        self.path.write_text("\n".join(LINES) + "\n", encoding="utf-8")


class TestReader(LogFileCase):

    def test_newest_entries_oldest_first(self):
        entries = read_entries(self.path, limit=2)

        self.assertIn("LLM call gemini failed", entries[0])
        self.assertIn("json line", entries[1])

    def test_traceback_stays_with_its_entry(self):
        entries = read_entries(self.path, request_id="r2")

        self.assertEqual(len(entries), 1)
        self.assertEqual(len(entries[0].splitlines()), 3)
        self.assertIn("señal", entries[0])

    def test_level_is_a_minimum(self):
        entries = read_entries(self.path, level="WARNING", limit=50)

        self.assertEqual(len(entries), 3)
        self.assertFalse(any("an old line" in entry for entry in entries))

    def test_workflow_filter(self):
        entries = read_entries(self.path, workflow_id="w9", limit=50)

        self.assertEqual(len(entries), 2)

    def test_old_lines_appear_only_without_filters(self):
        self.assertIn("an old line", read_entries(self.path, limit=50)[0])

    def test_small_chunks_read_the_same(self):
        expected = read_entries(self.path, limit=50)

        with patch.object(log_reader, "_CHUNK_BYTES", 7):
            self.assertEqual(read_entries(self.path, limit=50), expected)
        self.assertEqual(len(expected), 6)


class TestRoute(LogFileCase):

    def get(self, **params):
        with patch("api.server.get_log_file", return_value=self.path):
            return make_client(app).get("/system/logs", params=params)

    def test_default_and_filters(self):
        self.assertEqual(len(self.get().json()["logs"]), 6)  # 8 lines, 6 entries
        self.assertEqual(len(self.get(level="ERROR").json()["logs"]), 2)
        self.assertEqual(len(self.get(request_id="r3").json()["logs"]), 2)
        self.assertEqual(len(self.get(limit=1).json()["logs"]), 1)

    def test_invalid_parameters(self):
        for params in ({"level": "LOUD"}, {"limit": 0}, {"limit": 501}):
            with self.subTest(params=params):
                self.assertEqual(self.get(**params).status_code, 422)

    def test_missing_file(self):
        self.path.unlink()
        self.assertEqual(self.get().status_code, 404)


class TestStartupSummary(unittest.TestCase):

    def test_one_line_without_secret_values(self):
        with self.assertLogs("agent", "INFO") as logs:
            with make_client(app) as client:
                client.get("/")

        summary = [line for line in logs.output if "[API] Started:" in line]
        self.assertEqual(len(summary), 1)
        for field in ("data_dir=", "log_file=", "mcp_servers=", "api_key=set", "rate_limit_per_minute="):
            self.assertIn(field, summary[0])
        self.assertNotIn(TEST_API_KEY, summary[0])


if __name__ == "__main__":
    unittest.main()

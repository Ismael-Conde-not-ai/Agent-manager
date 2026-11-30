"""Phase 6 step 1: one readable log with requests and errors in it (O1, O3, O8)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import json
import logging
import os
import re
import sys
import unittest
from unittest.mock import patch

from agents.planner_agent import PlannerAgent
from api.server import app, manager
from core.logger import JsonFormatter, TextFormatter, configure_logging, make_formatter

LINE = re.compile(
    r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z (INFO|WARNING|ERROR) \S+ \[req=\S+ wf=\S+\] "
)


def make_record(message="hello", level=logging.INFO, name="agent", exc=False):
    exc_info = None
    if exc:
        try:
            raise ValueError("boom")
        except ValueError:
            exc_info = sys.exc_info()
    return logging.LogRecord(name, level, "/x/orchestrator.py", 1, message, None, exc_info)


class TestTextFormat(unittest.TestCase):

    def test_line_has_utc_time_level_source_and_ids(self):
        line = TextFormatter().format(make_record())

        self.assertRegex(line, LINE)
        self.assertIn(" INFO agent.orchestrator [req=- wf=-] hello", line)

    def test_other_loggers_keep_their_name(self):
        line = TextFormatter().format(make_record(name="uvicorn.error"))

        self.assertIn(" uvicorn.error ", line)

    def test_traceback_stays_inside_the_entry(self):
        text = TextFormatter().format(make_record(level=logging.ERROR, exc=True))
        first, *rest = text.splitlines()

        self.assertRegex(first, LINE)
        self.assertTrue(rest)
        self.assertTrue(all(line.startswith("  | ") for line in rest))
        self.assertIn("ValueError: boom", text)


class TestJsonFormat(unittest.TestCase):

    def test_one_json_object_per_line(self):
        text = JsonFormatter().format(make_record(level=logging.ERROR, exc=True))

        self.assertNotIn("\n", text)
        entry = json.loads(text)
        self.assertEqual((entry["level"], entry["logger"], entry["message"]),
                         ("ERROR", "agent.orchestrator", "hello"))
        self.assertIn("ValueError: boom", entry["exception"])

    def test_chosen_by_environment(self):
        with patch.dict(os.environ, {"AGENT_LOG_FORMAT": "JSON"}):
            self.assertIsInstance(make_formatter(), JsonFormatter)
        with patch.dict(os.environ, {"AGENT_LOG_FORMAT": ""}):
            self.assertIsInstance(make_formatter(), TextFormatter)


class TestCapture(unittest.TestCase):

    def test_uvicorn_errors_go_to_the_log_file(self):
        configure_logging()  # log_isolation points it at a temp file

        handlers = logging.getLogger("uvicorn").handlers
        root_handlers = logging.getLogger().handlers
        self.assertTrue(any(handler in root_handlers for handler in handlers))

    def test_every_request_is_logged_once_without_its_query(self):
        with self.assertLogs("agent.http", "INFO") as logs:
            make_client(app).get("/knowledge/search", params={"query": "private goal"})

        self.assertEqual(len(logs.output), 1)
        self.assertRegex(logs.output[0], r"GET /knowledge/search \d{3} \d+ms")
        self.assertNotIn("private goal", logs.output[0])

    def test_unexpected_error_is_a_json_500_with_an_id(self):
        secret = "database password=abc123"
        with patch.object(manager, "list_agents", side_effect=RuntimeError(secret)), \
             self.assertLogs("agent.http", "ERROR") as logs:
            response = make_client(app).get("/orchestrator/status")

        body = response.json()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn(secret, response.text)
        error_id = body["error"]["error_id"]
        logged = "\n".join(logs.output)
        self.assertIn(error_id, logged)
        self.assertIn(secret, logged)  # the traceback is in the log only

    def test_plan_parsing_failure_is_logged_not_printed(self):
        with self.assertLogs("agent", "WARNING") as logs:
            self.assertIsNone(PlannerAgent(memory_manager=object()).parse_plan("not json"))

        self.assertTrue(any("Plan parsing failed" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()

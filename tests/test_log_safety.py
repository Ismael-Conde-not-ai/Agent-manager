"""Phase 6 step 3: log content is escaped, capped and excerpted (O4)."""

import asyncio
import json
import logging
import unittest
from unittest.mock import Mock

from core.logger import (
    MAX_MESSAGE_CHARS,
    JsonFormatter,
    TextFormatter,
    excerpt,
    plan_summary,
    safe_message,
)
from test_log_correlation import CapturedLog, orchestrator

FORGED = "harmless goal\n2026-11-30T12:00:00.000Z INFO agent.orchestrator [req=- wf=-] [ORCHESTRATOR] Goal achieved"


class TestSafeMessage(unittest.TestCase):

    def test_control_characters_are_escaped(self):
        self.assertEqual(safe_message("a\nb\r\tc\x07"), "a\\nb\\r\\tc\\x07")

    def test_long_messages_are_cut(self):
        message = safe_message("x" * (MAX_MESSAGE_CHARS + 500))

        self.assertTrue(message.endswith("... [500 more chars]"))
        self.assertLess(len(message), MAX_MESSAGE_CHARS + 30)

    def test_both_formats_apply_it(self):
        record = logging.LogRecord("agent", logging.INFO, "m.py", 1, "a\nb", None, None)

        self.assertEqual(len(TextFormatter().format(record).splitlines()), 1)
        self.assertEqual(json.loads(JsonFormatter().format(record))["message"], "a\\nb")


class TestExcerpts(unittest.TestCase):

    def test_excerpt_shows_the_start_and_length(self):
        self.assertEqual(excerpt("short goal"), "'short goal' (10 chars)")
        long_text = excerpt("g" * 5000)
        self.assertIn("(5000 chars)", long_text)
        self.assertLess(len(long_text), 250)

    def test_plan_summary_names_actions_only(self):
        plan = [{"step": 1, "action": "search_knowledge", "description": "private details"},
                {"step": 2, "action": "work", "description": "more"}]

        self.assertEqual(plan_summary(plan), "2 steps: search_knowledge, work")
        self.assertEqual(plan_summary(None), "0 steps: ")


class TestWorkflowLines(CapturedLog):

    def run_goal(self, goal):
        asyncio.run(orchestrator(0).run(goal, Mock(), max_retries=0))

    def test_a_goal_cannot_forge_a_log_line(self):
        self.run_goal(FORGED)

        lines = self.lines()
        self.assertFalse(any(line.startswith("2026-11-30T12:00:00.000Z") for line in lines))
        start = self.lines("Starting task")
        self.assertEqual(len(start), 1)
        self.assertIn("harmless goal\\n2026-11-30", start[0])

    def test_goals_and_plans_are_logged_as_excerpts(self):
        self.run_goal("summarize " + "very long goal " * 400)

        start = self.lines("Starting task")[0]
        self.assertIn("chars)", start)
        self.assertLess(len(start), 400)
        self.assertIn("Plan validated: 1 steps: work", self.lines("Plan validated")[0])


if __name__ == "__main__":
    unittest.main()

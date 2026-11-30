"""Phase 5 step 6: persistent memory in prompts only when allowed; stale
files reported (M8)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from agents.planner_agent import PlannerAgent
from core.storage import data_path, project_path
from memory.agent_memory import find_unused_data_files
from memory.memory_context_builder import MemoryContextBuilder, load_prompt_keys
from memory_test_support import MemoryTestCase


class TestPromptKeys(MemoryTestCase):

    def setUp(self):
        super().setUp()
        self.manager.remember_persistently("preferred_language", "English")
        self.manager.remember_persistently("last_completed_week", "Week 11 Day 3")
        self.config = self.dir / "memory.json"

    def build(self, **kwargs):
        return MemoryContextBuilder(self.manager, **kwargs).build("any goal")

    def test_only_listed_keys_reach_the_context(self):
        self.config.write_text(json.dumps({"prompt_keys": ["preferred_language"]}), encoding="utf-8")

        context = self.build(config_path=str(self.config))

        self.assertIn("preferred_language: English", context)
        self.assertNotIn("last_completed_week", context)

    def test_config_edits_apply_on_the_next_build(self):
        self.config.write_text(json.dumps({"prompt_keys": []}), encoding="utf-8")
        builder = MemoryContextBuilder(self.manager, config_path=str(self.config))
        self.assertEqual(builder.build("any goal"), "")

        self.config.write_text(json.dumps({"prompt_keys": ["last_completed_week"]}), encoding="utf-8")

        self.assertIn("last_completed_week", builder.build("any goal"))

    def test_shipped_config_allows_no_keys(self):
        self.assertEqual(load_prompt_keys(project_path("config", "memory.json")), set())

        planner = PlannerAgent(memory_manager=self.manager)
        with patch("agents.planner_agent.geminiAI", return_value="[]") as llm:
            planner.create_plan("any goal")

        self.assertNotIn("Week 11 Day 3", llm.call_args.args[0])

    def test_missing_or_invalid_config_allows_none(self):
        self.assertEqual(load_prompt_keys(str(self.dir / "missing.json")), set())
        for text in ("{bad", '{"prompt_keys": "preferred_language"}', "[1]"):
            with self.subTest(text=text):
                self.config.write_text(text, encoding="utf-8")
                with self.assertLogs("agent", "ERROR"):
                    self.assertEqual(load_prompt_keys(str(self.config)), set())


class TestUnusedDataFiles(MemoryTestCase):

    def test_lists_only_files_no_store_uses(self):
        for name in ("agent_experience_memory.json", "memory.json.migrated", "experience_memory.json",
                     "test_memory.json", "agent_persistent_memory.json.corrupt-20261130"):
            (self.dir / name).write_text("{}", encoding="utf-8")
        (self.dir / "agents").mkdir()
        (self.dir / "old_folder").mkdir()

        self.assertEqual(
            find_unused_data_files(str(self.dir)),
            ["experience_memory.json", "old_folder", "test_memory.json"],
        )

    def test_missing_dir(self):
        self.assertEqual(find_unused_data_files(str(self.dir / "none")), [])

    def test_startup_reports_them_without_deleting(self):
        from api.server import app

        stale = Path(data_path("test_memory.json"))
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("{}", encoding="utf-8")
        self.addCleanup(stale.unlink)

        with self.assertLogs("agent", "WARNING") as logs:
            with make_client(app) as client:
                client.get("/")

        self.assertTrue(any("nothing uses" in line and "test_memory.json" in line for line in logs.output))
        self.assertTrue(stale.exists())


if __name__ == "__main__":
    unittest.main()

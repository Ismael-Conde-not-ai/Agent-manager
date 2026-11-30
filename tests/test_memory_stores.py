"""Persistent, experience and working memory, and MemoryManager."""

import os
import unittest
from unittest.mock import patch

from memory.experience_memory import ExperienceMemory
from memory.memory_manager import MemoryManager
from memory.persistent_memory import PersistentMemory
from memory_test_support import MemoryTestCase


class TestPersistentMemory(MemoryTestCase):

    def setUp(self):
        super().setUp()
        self.memory = PersistentMemory(path=str(self.dir / "memory.json"))

    def test_remember_recall_forget(self):
        self.memory.remember("last_goal", "Research AI agent planning")
        self.memory.remember("last_tool", "search_knowledge")

        self.assertEqual(self.memory.recall("last_goal"), "Research AI agent planning")
        self.assertTrue(self.memory.forget("last_tool"))
        self.assertFalse(self.memory.forget("last_tool"))
        self.assertIsNone(self.memory.recall("last_tool"))
        self.assertEqual(self.memory.count(), 1)

    def test_get_all_is_a_copy(self):
        self.memory.remember("k", "v")

        self.memory.get_all()["k"] = "changed"

        self.assertEqual(self.memory.recall("k"), "v")

    def test_key_must_be_a_non_empty_string(self):
        for key in ("", "  ", None, 3):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.memory.remember(key, "v")

    def test_survives_a_restart(self):
        self.memory.remember("last_goal", "Build a modular AI agent")

        reloaded = PersistentMemory(path=str(self.dir / "memory.json"))

        self.assertEqual(reloaded.recall("last_goal"), "Build a modular AI agent")


class TestExperienceMemory(MemoryTestCase):

    def setUp(self):
        super().setUp()
        self.memory = ExperienceMemory(path=str(self.dir / "experiences.json"))

    def test_record_adds_id_and_timestamp(self):
        entry = self.memory.record({"goal": "g", "action": "work", "success": True, "result": "r"})

        self.assertTrue(entry["id"])
        self.assertTrue(entry["created_at"])
        self.assertEqual(self.memory.count(), 1)

    def test_relevance(self):
        # From the former test_experience_relevance script.
        self.memory.record({
            "goal": "Research factual information about AI planning",
            "action": "search_knowledge", "success": True,
            "result": "Found reliable information about planning",
            "lesson": "Research before writing factual summaries",
        })
        self.memory.record({
            "goal": "Fix a Python file loading error",
            "action": "work", "success": False,
            "result": "The file path was incorrect",
            "error": "FileNotFoundError",
            "lesson": "Verify file paths before opening files",
        })
        planning = "Research factual information about AI planning"

        self.assertEqual(self.memory.search(planning)[0]["goal"], planning)
        self.assertEqual(
            self.memory.search("Prepare an evidence-based summary of AI planning")[0]["goal"],
            planning,
        )
        self.assertEqual(self.memory.search("Prepare a lesson about classroom pronunciation"), [])

    def test_best_match_first(self):
        self.memory.record({"goal": "Research RAG architecture", "action": "search_knowledge",
                            "success": True, "result": "Found relevant RAG documents"})
        self.memory.record({"goal": "Research AI planning", "action": "search_knowledge",
                            "success": True, "result": "Found planning documents"})

        results = self.memory.search(query="RAG research", limit=3)

        self.assertEqual(results[0]["goal"], "Research RAG architecture")

    def test_filters_and_limit(self):
        for success in (True, False, True):
            self.memory.record({"goal": "deploy", "action": "work", "success": success})

        self.assertEqual(len(self.memory.search("deploy", success=False)), 1)
        self.assertEqual(len(self.memory.search("deploy", action="rest")), 0)
        self.assertEqual(len(self.memory.search("deploy", limit=2)), 2)
        self.assertEqual(self.memory.search("deploy", limit=0), [])

    def test_survives_a_restart(self):
        self.memory.record({"goal": "g", "action": "work", "success": True})

        reloaded = ExperienceMemory(path=str(self.dir / "experiences.json"))

        self.assertEqual(reloaded.count(), 1)


class TestMemoryManager(MemoryTestCase):

    def test_working_memory(self):
        self.manager.remember("Task started")
        self.manager.remember("Research completed")

        self.assertEqual(self.manager.get_working_memory(), ["Task started", "Research completed"])
        self.manager.clear_working_memory()
        self.assertEqual(self.manager.get_working_memory(), [])

    def test_persistent_and_experience_survive_a_restart(self):
        self.manager.remember_persistently("factual_summary_rule", "Search first.")
        self.manager.record_experience({"goal": "Summarize", "action": "work", "success": False,
                                        "lesson": "Search first."})

        restarted = self.make_manager()

        self.assertEqual(restarted.recall_persistently("factual_summary_rule"), "Search first.")
        self.assertEqual(restarted.persistent_memory_count(), 1)
        self.assertEqual(restarted.search_experiences("Summarize")[0]["lesson"], "Search first.")
        self.assertTrue(restarted.forget_persistently("factual_summary_rule"))

    def test_default_files_follow_the_data_dir(self):
        manager = MemoryManager(data_dir=str(self.dir))

        self.assertEqual(manager.persistent.path, str(self.dir / "agent_persistent_memory.json"))
        self.assertEqual(manager.experience.path, str(self.dir / "agent_experience_memory.json"))

    def test_default_files_follow_agent_data_dir(self):
        with patch.dict(os.environ, {"AGENT_DATA_DIR": str(self.dir)}):
            manager = MemoryManager()

        self.assertEqual(manager.experience.path, os.path.join(str(self.dir), "agent_experience_memory.json"))


if __name__ == "__main__":
    unittest.main()

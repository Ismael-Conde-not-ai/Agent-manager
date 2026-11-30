"""Phase 5 step 2: one memory file per agent, and the legacy file (M2, M3)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agents.agent import AIagent
from memory.agent_memory import agent_memory_file, migrate_legacy_memory
from memory.experience_memory import ExperienceMemory
from memory.persistent_memory import PersistentMemory
from memory_test_support import MemoryTestCase


class AgentMemoryTestCase(MemoryTestCase):

    def make_agent(self, name, **kwargs):
        kwargs.setdefault("memory_path", agent_memory_file(name, data_dir=str(self.dir)))
        return AIagent(name, "goal", 100, "idle", knowledge_base=Mock(),
                       memory_manager=self.manager, **kwargs)


class TestAgentFiles(AgentMemoryTestCase):

    def test_each_agent_keeps_its_own_history(self):
        alpha = self.make_agent("Alpha")
        beta = self.make_agent("Beta")
        alpha.long_term_memory = [{"action": "work", "result": "alpha"}]
        beta.long_term_memory = [{"action": "rest", "result": "beta"}]
        alpha.save_memory()
        beta.save_memory()

        self.assertEqual(self.make_agent("Alpha").long_term_memory[0]["result"], "alpha")
        self.assertEqual(self.make_agent("Beta").long_term_memory[0]["result"], "beta")

    def test_default_path_is_per_agent_under_the_data_dir(self):
        with patch.dict(os.environ, {"AGENT_DATA_DIR": str(self.dir)}):
            agent = AIagent("Alpha", "goal", 100, "idle",
                            knowledge_base=Mock(), memory_manager=self.manager)

        self.assertEqual(Path(agent.memory_path), self.dir / "agents" / "Alpha.json")

    def test_names_cannot_leave_the_agents_folder(self):
        for name in ("../evil", "a/b", "..", ""):
            with self.subTest(name=name):
                path = Path(agent_memory_file(name, data_dir=str(self.dir)))
                self.assertEqual(path.parent, self.dir / "agents")

    def test_damaged_file_is_quarantined_and_logged(self):
        path = Path(agent_memory_file("Alpha", data_dir=str(self.dir)))
        path.parent.mkdir(parents=True)
        path.write_text('{"long_term": [ {"action": "work"}, ', encoding="utf-8")

        with self.assertLogs("agent", "ERROR"):
            agent = self.make_agent("Alpha")
        agent.save_memory()

        self.assertEqual(agent.long_term_memory, [])
        quarantined = list(path.parent.glob("Alpha.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertIn('"action": "work"', quarantined[0].read_text(encoding="utf-8"))

    def test_long_term_that_is_not_a_list_starts_empty(self):
        path = Path(agent_memory_file("Alpha", data_dir=str(self.dir)))
        path.parent.mkdir(parents=True)
        path.write_text('{"long_term": "oops"}', encoding="utf-8")

        with self.assertLogs("agent", "ERROR"):
            agent = self.make_agent("Alpha")

        self.assertEqual(agent.long_term_memory, [])


class TestClassDefaults(unittest.TestCase):

    def test_defaults_are_the_files_the_app_uses(self):
        with patch.dict(os.environ, {"AGENT_DATA_DIR": "X"}), \
             patch.object(PersistentMemory, "load"), patch.object(ExperienceMemory, "load"):
            self.assertEqual(PersistentMemory().path, os.path.join("X", "agent_persistent_memory.json"))
            self.assertEqual(ExperienceMemory().path, os.path.join("X", "agent_experience_memory.json"))


class TestLegacyMigration(AgentMemoryTestCase):

    def write_legacy(self, data):
        (self.dir / "memory.json").write_text(
            data if isinstance(data, str) else json.dumps(data), encoding="utf-8"
        )

    def migrate(self):
        return migrate_legacy_memory("Alpha", self.manager.persistent, data_dir=str(self.dir))

    def test_long_term_goes_to_the_agent_and_keys_to_persistent(self):
        self.write_legacy({
            "long_term": [{"action": "work", "result": "old"}],
            "last_goal": "Build a modular AI agent",
            "last_completed_week": "Week 11 Day 3",
        })

        summary = self.migrate()

        self.assertEqual(summary["long_term_entries"], 1)
        self.assertEqual(self.make_agent("Alpha").long_term_memory[0]["result"], "old")
        self.assertEqual(self.manager.recall_persistently("last_goal"), "Build a modular AI agent")
        self.assertFalse((self.dir / "memory.json").exists())
        self.assertTrue((self.dir / "memory.json.migrated").exists())

    def test_runs_once(self):
        self.write_legacy({"long_term": []})
        self.migrate()

        self.assertIsNone(self.migrate())

    def test_existing_data_is_never_overwritten(self):
        agent = self.make_agent("Alpha")
        agent.long_term_memory = [{"action": "rest", "result": "current"}]
        agent.save_memory()
        self.manager.remember_persistently("last_goal", "current goal")
        self.write_legacy({"long_term": [{"result": "old"}], "last_goal": "old goal"})

        with self.assertLogs("agent", "WARNING"):
            summary = self.migrate()

        self.assertEqual(self.make_agent("Alpha").long_term_memory[0]["result"], "current")
        self.assertEqual(self.manager.recall_persistently("last_goal"), "current goal")
        self.assertEqual(summary["kept_existing_keys"], ["last_goal"])
        self.assertIn("old goal", (self.dir / "memory.json.migrated").read_text(encoding="utf-8"))

    def test_damaged_legacy_file_is_quarantined(self):
        self.write_legacy("{bad")

        with self.assertLogs("agent", "ERROR"):
            self.migrate()

        self.assertEqual(len(list(self.dir.glob("memory.json.corrupt-*"))), 1)
        self.assertFalse((self.dir / "memory.json").exists())

    def test_nothing_to_migrate(self):
        self.assertIsNone(self.migrate())


class TestMigrationAtStartup(unittest.TestCase):

    def test_lifespan_runs_the_migration(self):
        from api.server import app

        with patch("api.server.migrate_legacy_memory") as migrate:
            with make_client(app) as client:
                client.get("/")

        self.assertEqual(migrate.call_args.args[0], "Alpha")

    def test_failed_migration_does_not_stop_the_api(self):
        from api.server import app

        with patch("api.server.migrate_legacy_memory", side_effect=OSError("disk")), \
             self.assertLogs("agent", "WARNING") as logs:
            with make_client(app) as client:
                self.assertEqual(client.get("/").status_code, 200)

        self.assertTrue(any("Legacy memory migration failed" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()

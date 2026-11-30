import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.storage import PROJECT_ROOT, atomic_write_json, quarantine_file
from knowledge.document_registry import DocumentRegistry
from memory.experience_memory import ExperienceMemory
from memory.persistent_memory import PersistentMemory


class StorageTestCase(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.dir = Path(self.temp_dir.name)


class TestAtomicWrite(StorageTestCase):

    def test_writes_json_and_creates_directory(self):
        path = self.dir / "nested" / "file.json"

        atomic_write_json(path, {"a": "ñ"})

        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": "ñ"})

    def test_failed_write_keeps_previous_file_and_leaves_no_temp(self):
        path = self.dir / "file.json"
        atomic_write_json(path, {"version": 1})

        with self.assertRaises(TypeError):
            atomic_write_json(path, {"bad": object()})

        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": 1})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["file.json"])

    def test_crash_during_replace_keeps_previous_file(self):
        path = self.dir / "file.json"
        atomic_write_json(path, {"version": 1})

        with patch("core.storage.os.replace", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                atomic_write_json(path, {"version": 2})

        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": 1})

    def test_quarantine_moves_file_aside(self):
        path = self.dir / "file.json"
        path.write_text("broken", encoding="utf-8")

        moved = quarantine_file(path)

        self.assertFalse(path.exists())
        self.assertEqual(moved.read_text(encoding="utf-8"), "broken")
        self.assertTrue(moved.name.startswith("file.json.corrupt-"))


class TestCorruptFilesDoNotStopStartup(StorageTestCase):

    def test_persistent_memory_quarantines_corrupt_file(self):
        path = self.dir / "memory.json"
        path.write_text('{"truncated": ', encoding="utf-8")

        memory = PersistentMemory(path=str(path))

        self.assertEqual(memory.get_all(), {})
        quarantined = list(self.dir.glob("memory.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_text(encoding="utf-8"), '{"truncated": ')

        memory.remember("k", "v")
        self.assertEqual(PersistentMemory(path=str(path)).recall("k"), "v")

    def test_experience_memory_quarantines_wrong_type(self):
        path = self.dir / "experiences.json"
        path.write_text('{"not": "a list"}', encoding="utf-8")

        memory = ExperienceMemory(path=str(path))

        self.assertEqual(memory.count(), 0)
        self.assertEqual(len(list(self.dir.glob("experiences.json.corrupt-*"))), 1)


class TestExperienceCap(StorageTestCase):

    def test_oldest_experiences_are_dropped(self):
        path = self.dir / "experiences.json"
        memory = ExperienceMemory(path=str(path), max_experiences=3)

        for index in range(5):
            memory.record({"goal": f"g{index}", "action": "work", "success": True})

        goals = [item["goal"] for item in ExperienceMemory(path=str(path)).get_all()]
        self.assertEqual(goals, ["g2", "g3", "g4"])

    def test_cap_must_be_positive(self):
        with self.assertRaises(ValueError):
            ExperienceMemory(path=str(self.dir / "e.json"), max_experiences=0)


class TestProjectRelativeDefaults(StorageTestCase):

    def test_defaults_do_not_depend_on_working_directory(self):
        original = os.getcwd()
        os.chdir(self.dir)
        # The defaults, as when AGENT_DATA_DIR is not set.
        environment = {k: v for k, v in os.environ.items() if k != "AGENT_DATA_DIR"}
        try:
            with patch("memory.persistent_memory.PersistentMemory.load"), patch(
                "knowledge.document_registry.DocumentRegistry.load"
            ), patch.dict(os.environ, environment, clear=True):
                persistent = PersistentMemory()
                registry = DocumentRegistry()
        finally:
            os.chdir(original)

        # Not memory.json: that was the legacy AIagent file.
        self.assertEqual(
            Path(persistent.path), PROJECT_ROOT / "data" / "agent_persistent_memory.json"
        )
        self.assertEqual(
            Path(registry.path), PROJECT_ROOT / "data" / "document_registry.json"
        )


if __name__ == "__main__":
    unittest.main()

"""Memory stores on temp files, so tests never touch the real data/."""

import tempfile
import unittest
from pathlib import Path

from memory.experience_memory import ExperienceMemory
from memory.memory_manager import MemoryManager
from memory.persistent_memory import PersistentMemory


class MemoryTestCase(unittest.TestCase):
    """Gives each test `self.dir` (a temp dir) and `self.manager`."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.manager = self.make_manager()

    def make_manager(self):
        """A new MemoryManager on the same files (a restart)."""
        return MemoryManager(
            persistent=PersistentMemory(path=str(self.dir / "persistent.json")),
            experience=ExperienceMemory(path=str(self.dir / "experiences.json")),
        )

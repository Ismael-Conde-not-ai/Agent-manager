"""Phase 5 step 4: concurrent writers (M6)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core.process_lock import DataDirLock
from core.storage import atomic_write_json, data_path
from memory_test_support import MemoryTestCase

ROOT = Path(__file__).resolve().parent.parent

HOLD_LOCK = """
import sys
sys.path.insert(0, sys.argv[2])
from core.process_lock import DataDirLock
lock = DataDirLock(sys.argv[1])
print("locked" if lock.acquire() else "busy", flush=True)
sys.stdin.read()
"""


def run_threads(target, count=8):
    errors = []

    def guarded(n):
        try:
            target(n)
        except Exception as error:  # noqa: BLE001
            errors.append(repr(error))

    threads = [threading.Thread(target=guarded, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


class TestThreads(MemoryTestCase):

    def test_persistent_writes(self):
        persistent = self.manager.persistent

        errors = run_threads(lambda n: [persistent.remember(f"k{n}_{i}", i) for i in range(200)])

        self.assertEqual(errors, [])
        saved = json.loads(Path(persistent.path).read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 1600)

    def test_experience_records_and_searches(self):
        def work(n):
            for i in range(50):
                self.manager.record_experience(
                    {"goal": f"goal {n}", "action": "work", "success": True, "result": str(i)}
                )
                self.manager.search_experiences(f"goal {n}")

        errors = run_threads(work)

        self.assertEqual(errors, [])
        saved = json.loads(Path(self.manager.experience.path).read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 400)


class TestReplaceRetry(unittest.TestCase):

    def test_brief_permission_errors_are_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "x.json"
            real_replace = os.replace
            calls = []

            def flaky(source, target):
                calls.append(1)
                if len(calls) < 3:
                    raise PermissionError("in use")
                real_replace(source, target)

            with patch("core.storage.os.replace", side_effect=flaky):
                atomic_write_json(path, {"ok": True})

            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual(len(calls), 3)

    def test_a_lasting_permission_error_is_raised(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch("core.storage.os.replace", side_effect=PermissionError("in use")), \
                 patch("core.storage._REPLACE_DELAY_SECONDS", 0):
                with self.assertRaises(PermissionError):
                    atomic_write_json(Path(temp) / "x.json", {})
            self.assertEqual(list(Path(temp).glob("*.tmp")), [])


class HeldLock:
    """Another process holding a DataDirLock until closed."""

    def __init__(self, path):
        self.process = subprocess.Popen(
            [sys.executable, "-c", HOLD_LOCK, str(path), str(ROOT)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.state = self.process.stdout.readline().strip()

    def close(self):
        self.process.stdin.close()
        self.process.wait(30)
        self.process.stdout.close()


class TestDataDirLock(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / ".agent_manager.lock"

    def test_second_process_cannot_take_it(self):
        held = HeldLock(self.path)
        try:
            self.assertEqual(held.state, "locked")
            self.assertFalse(DataDirLock(str(self.path)).acquire())
        finally:
            held.close()

        lock = DataDirLock(str(self.path))
        self.assertTrue(lock.acquire())
        lock.release()

    def test_release_lets_another_process_take_it(self):
        lock = DataDirLock(str(self.path))
        self.assertTrue(lock.acquire())
        lock.release()

        held = HeldLock(self.path)
        try:
            self.assertEqual(held.state, "locked")
        finally:
            held.close()

    def test_api_warns_when_another_process_uses_the_data_dir(self):
        from api.server import app

        held = HeldLock(data_path(".agent_manager.lock"))
        try:
            self.assertEqual(held.state, "locked")
            with self.assertLogs("agent", "WARNING") as logs:
                with make_client(app) as client:
                    self.assertEqual(client.get("/").status_code, 200)
        finally:
            held.close()

        self.assertTrue(any("Another Agent Manager process" in line for line in logs.output))

    def test_api_takes_and_releases_the_lock(self):
        from api.server import app

        with make_client(app) as client:
            client.get("/")
            held = HeldLock(data_path(".agent_manager.lock"))
            try:
                self.assertEqual(held.state, "busy")
            finally:
                held.close()

        held = HeldLock(data_path(".agent_manager.lock"))
        try:
            self.assertEqual(held.state, "locked")
        finally:
            held.close()


if __name__ == "__main__":
    unittest.main()

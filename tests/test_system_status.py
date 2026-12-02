"""Phase 6 step 4: a status that reflects every part (O5, O11)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from api.server import app
from api.status import build_status, quarantined_files


class TestBuildStatus(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.application = Mock()
        self.application.manager.mcp_manager.server_status.return_value = [
            {"name": "srv", "status": "connected", "error": None},
        ]
        self.application.knowledge_base.last_sync = {
            "finished_at": "2026-11-30T10:00:00+00:00", "success": True,
            "result": {"skipped": [{"source": "bad.txt", "reason": "x"}]},
        }
        self.application.knowledge_base.syncing = False
        self.application.memory_manager.experience.count.return_value = 3
        self.application.memory_manager.persistent_memory_count.return_value = 1
        self.state = SimpleNamespace(started_at=1_000_000.0, data_lock_held=True)
        env = patch.dict(os.environ, {"GEMINI_API_KEY": "set"})
        env.start()
        self.addCleanup(env.stop)

    def status(self):
        return build_status(self.application, self.state, data_dir=str(self.data))

    def test_all_good(self):
        status = self.status()

        self.assertEqual((status["status"], status["reasons"]), ("ok", []))
        self.assertEqual(status["checks"]["knowledge"]["skipped_documents"], 1)
        self.assertEqual(status["checks"]["memory"]["experiences"], 3)
        self.assertGreater(status["uptime_seconds"], 0)

    def assert_degraded(self, words):
        status = self.status()
        self.assertEqual(status["status"], "degraded")
        self.assertTrue(any(words in reason for reason in status["reasons"]), status["reasons"])

    def test_mcp_server_down(self):
        self.application.manager.mcp_manager.server_status.return_value = [
            {"name": "srv", "status": "down", "error": "mcp_connection_lost"},
        ]
        self.assert_degraded("MCP servers not connected: srv")

    def test_failed_knowledge_sync(self):
        self.application.knowledge_base.last_sync = {"success": False, "error": "ValueError"}
        self.assert_degraded("Last knowledge sync failed (ValueError)")

    def test_quarantined_files(self):
        (self.data / "agents").mkdir()
        (self.data / "agents" / "Alpha.json.corrupt-20261130T1").write_text("x")
        (self.data / "document_registry.json.corrupt-20261130T2").write_text("x")

        self.assertEqual(
            quarantined_files(str(self.data)),
            ["document_registry.json.corrupt-20261130T2",
             os.path.join("agents", "Alpha.json.corrupt-20261130T1")],
        )
        self.assert_degraded("2 damaged file(s)")

    def test_another_process_on_the_data_dir(self):
        self.state.data_lock_held = False
        self.assert_degraded("Another process is using the data dir")

    def test_lock_unknown_outside_the_lifespan_is_not_a_problem(self):
        self.state = SimpleNamespace()

        status = self.status()

        self.assertEqual(status["status"], "ok")
        self.assertIsNone(status["uptime_seconds"])

    def test_missing_llm_key(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assert_degraded("GEMINI_API_KEY is not set")


class TestRoutes(unittest.TestCase):

    def test_status_route_under_the_lifespan(self):
        with make_client(app) as client:
            body = client.get("/system/status").json()

        self.assertIn(body["status"], ("ok", "degraded"))
        self.assertTrue(body["checks"]["data_dir"]["lock_held"])
        self.assertIsInstance(body["uptime_seconds"], int)
        self.assertEqual(
            set(body["checks"]), {"mcp", "knowledge", "memory", "data_dir", "llm", "settings", "workflows"}
        )

    def test_status_route_needs_the_api_key(self):
        self.assertEqual(make_client(app, headers={}).get("/system/status").status_code, 401)

    def test_public_health_keeps_its_fields(self):
        body = make_client(app).get("/system/health").json()

        self.assertEqual(set(body), {"status", "agent_loaded", "mcp"})
        self.assertEqual(set(body["mcp"]), {"connected", "down"})


if __name__ == "__main__":
    unittest.main()

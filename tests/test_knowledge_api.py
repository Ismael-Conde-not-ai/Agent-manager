"""Phase 4 step 4: the index is kept current (K4)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

from api.server import app, manager
from core.limits import rag_sync_on_startup
from knowledge_test_support import KnowledgeTestCase


class TestSyncSetting(unittest.TestCase):

    def test_on_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(rag_sync_on_startup())

    def test_can_be_turned_off(self):
        for value in ("0", "false", "No", " off "):
            with self.subTest(value=value):
                with patch.dict(os.environ, {"AGENT_RAG_SYNC_ON_STARTUP": value}):
                    self.assertFalse(rag_sync_on_startup())


class KnowledgeApiTestCase(KnowledgeTestCase):
    """The app's knowledge base swapped for a temp one."""

    def setUp(self):
        super().setUp()
        swap = patch.object(manager, "knowledge_base", self.kb)
        swap.start()
        self.addCleanup(swap.stop)


class TestRoutes(KnowledgeApiTestCase):

    def test_sync_route_indexes_and_reports(self):
        with make_client(app) as client:
            response = client.post("/knowledge/sync")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(sorted(body["added"]), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(body["skipped"], [])

    def test_edited_document_is_served_fresh_after_sync(self):
        self.kb.sync()
        self.write("tools.txt", "Tools now include a telescope.")

        with make_client(app) as client:
            client.post("/knowledge/sync")

        results = self.kb.search("telescope", limit=1, source="tools.txt")
        self.assertIn("telescope", results[0]["text"])

    def test_sync_already_running_is_a_conflict(self):
        self.kb.syncing = True

        with make_client(app) as client:
            response = client.post("/knowledge/sync")

        self.assertEqual(response.status_code, 409)

    def test_failed_sync_is_a_clean_error(self):
        with patch.object(self.kb.document_sync, "sync", side_effect=RuntimeError("disk")):
            with make_client(app) as client:
                response = client.post("/knowledge/sync")

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "knowledge_sync_failed")
        self.assertFalse(self.kb.last_sync["success"])
        self.assertFalse(self.kb.syncing)

    def test_status_route(self):
        self.kb.sync()

        with make_client(app) as client:
            body = client.get("/knowledge/status").json()

        self.assertEqual(body["documents"], 3)
        self.assertEqual(body["chunks"], 3)
        self.assertFalse(body["syncing"])
        self.assertTrue(body["last_sync"]["success"])
        self.assertEqual(body["inconsistencies"], [])

    def test_routes_need_the_api_key(self):
        with make_client(app, headers={}) as client:
            self.assertEqual(client.post("/knowledge/sync").status_code, 401)
            self.assertEqual(client.get("/knowledge/status").status_code, 401)


class TestStartupSync(KnowledgeApiTestCase):

    def wait_for(self, condition, timeout=30):
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        return condition()

    def test_startup_syncs_in_the_background(self):
        with patch.dict(os.environ, {"AGENT_RAG_SYNC_ON_STARTUP": "1"}):
            with make_client(app) as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertTrue(self.wait_for(lambda: self.kb.last_sync is not None))

        self.assertTrue(self.kb.last_sync["success"])
        self.assertEqual(len(self.kb.registry.documents), 3)

    def test_failed_startup_sync_is_logged_and_the_api_starts(self):
        with patch.dict(os.environ, {"AGENT_RAG_SYNC_ON_STARTUP": "1"}), \
             patch.object(self.kb.document_sync, "sync", side_effect=RuntimeError("boom")), \
             self.assertLogs("agent", "WARNING") as logs:
            with make_client(app) as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertTrue(self.wait_for(lambda: self.kb.last_sync is not None))

        self.assertTrue(any("Startup knowledge sync failed" in line for line in logs.output))

    def test_no_startup_sync_when_turned_off(self):
        self.kb.sync = Mock()

        with patch.dict(os.environ, {"AGENT_RAG_SYNC_ON_STARTUP": "0"}):
            with make_client(app) as client:
                client.get("/")

        self.kb.sync.assert_not_called()


class TestLock(KnowledgeTestCase):

    def test_writers_wait_for_each_other(self):
        finished = threading.Event()

        def update():
            self.kb.update_document("tools.txt")
            finished.set()

        with self.kb._lock:
            worker = threading.Thread(target=update)
            worker.start()
            self.assertFalse(finished.wait(0.5))
        self.assertTrue(finished.wait(30))
        worker.join()


if __name__ == "__main__":
    unittest.main()

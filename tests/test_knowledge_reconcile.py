"""Phase 4 step 3: the registry is checked against Chroma itself (K1, K6)."""

import json
import unittest

from knowledge.document_events import MAX_EVENTS, DocumentEvents
from knowledge.document_history import DocumentHistory
from knowledge.document_registry import DocumentRegistry
from knowledge_test_support import KnowledgeTestCase


class TestOrphans(KnowledgeTestCase):

    def lose_registry(self):
        self.kb.registry.documents = {}
        self.kb.registry.save()

    def test_orphan_of_a_deleted_file_is_reported_and_removed(self):
        # The K1 probe: registry lost, then a file deleted.
        self.kb.sync()
        self.lose_registry()
        (self.docs / "tools.txt").unlink()

        problems = self.kb.check_consistency()
        result = self.kb.sync()

        orphans = [p["source"] for p in problems if p["status"]["orphan"]]
        self.assertIn("tools.txt", orphans)
        self.assertIn({"source": "tools.txt", "action": "deleted", "success": True}, result["repaired"])
        self.assertEqual(self.kb.vector_store.get_chunk_count("tools.txt"), 0)
        self.assertEqual(self.kb.search("functions", source="tools.txt"), [])
        self.assertEqual(self.kb.check_consistency(), [])

    def test_lost_registry_is_rebuilt_by_sync(self):
        self.kb.sync()
        self.lose_registry()

        result = self.kb.sync()

        self.assertEqual(sorted(result["added"]), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(self.kb.check_consistency(), [])

    def test_chunks_without_a_source_are_removed(self):
        self.kb.sync()
        self.kb.vector_store.add_document("stray", "no metadata at all")

        problems = self.kb.check_consistency()
        self.kb.sync()

        self.assertEqual(problems[-1]["source"], None)
        self.assertEqual(problems[-1]["status"]["unlabeled_chunk_ids"], ["stray"])
        self.assertEqual(self.kb.vector_store.count(), 3)


class TestStaleChunks(KnowledgeTestCase):

    documents = {"long.txt": " ".join(f"w{i}" for i in range(2000))}

    def test_chunks_from_another_version_are_inconsistent(self):
        self.kb.sync()
        self.kb.vector_store.add_document(
            "long.txt_chunk_0", "old text",
            {"source": "long.txt", "file_hash": "old", "chunk_index": 0},
        )

        status = self.kb.get_document_status("long.txt")

        self.assertFalse(status["hash_matches"])
        self.assertFalse(status["consistent"])

    def test_shorter_reindex_leaves_no_old_chunks(self):
        self.kb.sync()
        self.kb.registry.documents = {}  # the "added" path, not "updated"
        self.write("long.txt", "now short")

        self.kb.sync()

        self.assertEqual(self.kb.vector_store.get_chunk_count("long.txt"), 1)
        self.assertEqual(self.kb.check_consistency(), [])


class TestDamagedBookkeeping(KnowledgeTestCase):

    def damage(self, name, text="{bad"):
        path = self.root / "data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def quarantined(self, name):
        return list((self.root / "data").glob(f"{name}.corrupt-*"))

    def test_damaged_files_are_quarantined_not_overwritten(self):
        for cls, name in (
            (DocumentRegistry, "document_registry.json"),
            (DocumentHistory, "document_history.json"),
            (DocumentEvents, "knowledge_events.json"),
        ):
            with self.subTest(name=name):
                path = self.damage(name)

                with self.assertLogs("agent", "ERROR"):
                    store = cls(str(path))

                self.assertFalse(path.exists())
                self.assertEqual(len(self.quarantined(name)), 1)
                self.assertEqual(self.quarantined(name)[0].read_text(encoding="utf-8"), "{bad")
                self.assertFalse(store.__dict__[{"document_registry.json": "documents",
                    "document_history.json": "history",
                    "knowledge_events.json": "events"}[name]])

    def test_wrong_json_type_is_quarantined(self):
        path = self.damage("document_registry.json", "[1, 2]")

        with self.assertLogs("agent", "ERROR"):
            registry = DocumentRegistry(str(path))

        self.assertEqual(registry.documents, {})
        self.assertEqual(len(self.quarantined("document_registry.json")), 1)

    def test_next_sync_rebuilds_a_quarantined_registry(self):
        self.kb.sync()
        self.kb.close()
        self.damage("document_registry.json")

        with self.assertLogs("agent", "ERROR"):
            kb = self.make_kb()
        kb.sync()

        self.assertEqual(sorted(kb.registry.documents), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(kb.check_consistency(), [])


class TestHistoryAndEventLimits(KnowledgeTestCase):

    def test_unchanged_reindex_adds_no_version(self):
        self.kb.sync()
        for _ in range(3):
            self.kb.update_document("planning.txt")

        self.assertEqual(len(self.kb.history.get_history("planning.txt")), 1)

    def test_changed_content_adds_a_version(self):
        self.kb.sync()
        self.write("planning.txt", "different")
        self.kb.update_document("planning.txt")

        self.assertEqual(len(self.kb.history.get_history("planning.txt")), 2)

    def test_events_are_capped(self):
        path = self.root / "events.json"
        path.write_text(json.dumps([{"event": "OLD", "source": "x"}] * MAX_EVENTS), encoding="utf-8")
        events = DocumentEvents(str(path))

        events.add_event("INDEX", "new.txt")

        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), MAX_EVENTS)
        self.assertEqual(saved[-1]["source"], "new.txt")


if __name__ == "__main__":
    unittest.main()

"""Phase 4 step 2: one bad file never stops a sync (K2, K5)."""

import os
import shutil
import unittest
from unittest.mock import patch

from core.limits import rag_max_document_bytes
from knowledge.document_loader import DocumentLoadError
from knowledge_test_support import KnowledgeTestCase


class TestBadFiles(KnowledgeTestCase):

    def write_bytes(self, name, data):
        (self.docs / name).write_bytes(data)

    def test_non_utf8_file_is_skipped_and_the_rest_indexed(self):
        # Sorted first, so it used to abort the sync before the others.
        self.write_bytes("a_latin.txt", "caf\xe9".encode("latin-1"))

        result = self.kb.sync()

        self.assertEqual(sorted(result["added"]), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(result["skipped"], [
            {"source": "a_latin.txt", "reason": "file is not valid UTF-8"},
        ])
        self.assertIsNone(self.kb.registry.get("a_latin.txt"))

    def test_file_over_the_size_cap_is_skipped(self):
        self.write("big.txt", "word " * 300)

        with patch.dict(os.environ, {"AGENT_RAG_MAX_DOCUMENT_BYTES": "1000"}):
            result = self.kb.sync()

        self.assertEqual([s["source"] for s in result["skipped"]], ["big.txt"])
        self.assertIn("limit is 1000", result["skipped"][0]["reason"])
        self.assertIn("tools.txt", result["added"])

    def test_default_size_cap_is_1_mb(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(rag_max_document_bytes(), 1024 * 1024)

    def test_indexed_file_that_turns_unreadable_keeps_its_index(self):
        self.kb.sync()
        self.write_bytes("tools.txt", b"\xff\xfe broken")

        result = self.kb.sync()

        self.assertEqual(result["deleted"], [])
        self.assertEqual([s["source"] for s in result["skipped"]], ["tools.txt"])
        self.assertEqual(self.kb.vector_store.get_chunk_count("tools.txt"), 1)

    def test_repair_of_unreadable_file_is_reported_not_raised(self):
        self.kb.sync()
        self.write_bytes("tools.txt", b"\xff\xfe broken")

        result = self.kb.repair_document("tools.txt")

        self.assertEqual(result["action"], "skipped")
        self.assertFalse(result["success"])

    def test_update_of_unreadable_file_raises_a_clear_error(self):
        self.write_bytes("tools.txt", b"\xff\xfe broken")

        with self.assertRaises(DocumentLoadError) as context:
            self.kb.update_document("tools.txt")

        self.assertEqual(context.exception.source, "tools.txt")

    def test_missing_folder_means_no_documents(self):
        self.kb.sync()
        shutil.rmtree(self.docs)

        result = self.kb.sync()

        self.assertEqual(sorted(result["deleted"]), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(result["skipped"], [])


class TestIndexBookkeeping(KnowledgeTestCase):

    documents = {"big.txt": " ".join(f"w{i}" for i in range(2000)), "empty.txt": ""}

    def test_multi_chunk_file_logs_one_index_event(self):
        self.kb.sync()

        self.assertEqual(self.kb.registry.get("big.txt")["chunk_count"], 5)
        self.assertEqual(self.kb.vector_store.get_chunk_count("big.txt"), 5)
        index_events = [
            e for e in self.kb.events.get_events("big.txt") if e["event"] == "INDEX"
        ]
        self.assertEqual(len(index_events), 1)

    def test_registry_is_written_after_the_chunks(self):
        written = []
        original_set = self.kb.registry.set

        def record_set(source, metadata):
            written.append(self.kb.vector_store.get_chunk_count(source))
            original_set(source, metadata)

        with patch.object(self.kb.registry, "set", side_effect=record_set):
            self.kb.sync()

        # One write per file (big.txt, then empty.txt), each after its chunks.
        self.assertEqual(written, [5, 0])

    def test_empty_file_is_added_once_and_is_consistent(self):
        first = self.kb.sync()
        second = self.kb.sync()

        self.assertIn("empty.txt", first["added"])
        self.assertEqual(second["added"], [])
        self.assertEqual(second["repaired"], [])
        self.assertEqual(self.kb.registry.get("empty.txt")["chunk_count"], 0)
        self.assertTrue(self.kb.get_document_status("empty.txt")["consistent"])


if __name__ == "__main__":
    unittest.main()

"""Sync, update, history, events, consistency and repair on temp stores."""

import unittest

from knowledge_test_support import KnowledgeTestCase


class TestSync(KnowledgeTestCase):

    def test_first_sync_indexes_every_document(self):
        result = self.kb.sync()

        self.assertEqual(sorted(result["added"]), ["ai_notes.txt", "planning.txt", "tools.txt"])
        self.assertEqual(result["updated"], [])
        self.assertEqual(result["deleted"], [])
        self.assertEqual(self.kb.registry.get("tools.txt")["chunk_count"], 1)
        self.assertEqual(self.kb.vector_store.get_chunk_count("tools.txt"), 1)

    def test_second_sync_changes_nothing(self):
        self.kb.sync()

        result = self.kb.sync()

        self.assertEqual(
            (result["added"], result["updated"], result["deleted"], result["repaired"]),
            ([], [], [], []),
        )

    def test_changed_document_is_updated(self):
        self.kb.sync()
        self.write("tools.txt", "Tools now include a calculator.")

        result = self.kb.sync()

        self.assertEqual(result["updated"], ["tools.txt"])
        results = self.kb.search("calculator", limit=1, source="tools.txt")
        self.assertIn("calculator", results[0]["text"])

    def test_removed_document_is_deleted(self):
        self.kb.sync()
        (self.docs / "tools.txt").unlink()

        result = self.kb.sync()

        self.assertEqual(result["deleted"], ["tools.txt"])
        self.assertIsNone(self.kb.registry.get("tools.txt"))
        self.assertEqual(self.kb.vector_store.get_chunk_count("tools.txt"), 0)

    def test_state_survives_a_new_instance(self):
        self.kb.sync()
        self.kb.close()

        reopened = self.make_kb()

        self.assertEqual(reopened.sync()["added"], [])
        self.assertEqual(reopened.vector_store.get_chunk_count("planning.txt"), 1)


class TestUpdateDocument(KnowledgeTestCase):

    def test_update_reindexes_the_file(self):
        self.kb.sync()
        self.write("planning.txt", "Plans are revised after evaluation.")

        self.assertTrue(self.kb.update_document("planning.txt"))

        results = self.kb.search("revised", limit=1, source="planning.txt")
        self.assertEqual(results[0]["text"], "Plans are revised after evaluation.")

    def test_missing_file_returns_false(self):
        self.assertFalse(self.kb.update_document("missing.txt"))


class TestHistoryAndEvents(KnowledgeTestCase):

    def test_sync_records_history_and_events(self):
        self.kb.sync()
        self.write("planning.txt", "A new plan.")
        self.kb.sync()

        versions = self.kb.history.get_history("planning.txt")
        self.assertEqual([v["version"] for v in versions], [1, 2])
        self.assertNotEqual(versions[0]["file_hash"], versions[1]["file_hash"])
        kinds = [e["event"] for e in self.kb.events.get_events("planning.txt")]
        self.assertEqual(kinds, ["INDEX", "DELETE", "INDEX"])


class TestConsistency(KnowledgeTestCase):

    def test_consistent_after_sync(self):
        self.kb.sync()

        self.assertEqual(self.kb.check_consistency(), [])
        status = self.kb.get_document_status("planning.txt")
        self.assertTrue(status["consistent"])

    def test_missing_chunks_are_reported_and_repaired(self):
        self.kb.sync()
        self.kb.vector_store.delete_by_source("tools.txt")

        problems = self.kb.check_consistency()
        repaired = self.kb.repair_inconsistencies()

        self.assertEqual([p["source"] for p in problems], ["tools.txt"])
        self.assertEqual(repaired[0]["action"], "reindexed")
        self.assertEqual(self.kb.check_consistency(), [])

    def test_unknown_document_status(self):
        self.assertEqual(
            self.kb.get_document_status("nope.txt"),
            {"exists_in_registry": False, "exists_in_vector_store": False,
             "actual_chunks": 0, "consistent": False},
        )


if __name__ == "__main__":
    unittest.main()

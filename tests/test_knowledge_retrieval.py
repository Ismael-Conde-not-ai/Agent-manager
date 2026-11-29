"""Loading, search and context building on a temp knowledge base."""

import unittest

from core.storage import project_path
from knowledge.context_builder import ContextBuilder
from knowledge.document_loader import DocumentLoader
from knowledge_test_support import KnowledgeTestCase


class TestIsolation(KnowledgeTestCase):

    def test_stores_live_in_the_given_data_dir(self):
        data = str(self.root / "data")
        for path in (self.kb.registry.path, self.kb.history.path, self.kb.events.path):
            self.assertTrue(str(path).startswith(data), path)
        self.assertFalse(data.startswith(project_path("data")))


class TestLoader(KnowledgeTestCase):

    def test_loads_only_txt_files_with_metadata(self):
        self.write("notes.md", "not a text document")

        documents = DocumentLoader(str(self.docs), str(self.categories_path)).load_documents()

        names = sorted(d["file_name"] for d in documents)
        self.assertEqual(names, ["ai_notes.txt", "planning.txt", "tools.txt"])
        planning = next(d for d in documents if d["file_name"] == "planning.txt")
        self.assertEqual(planning["metadata"]["source"], "planning.txt")
        self.assertEqual(planning["metadata"]["category"], "planning")
        self.assertEqual(len(planning["metadata"]["file_hash"]), 32)


class TestSearch(KnowledgeTestCase):

    def setUp(self):
        super().setUp()
        self.kb.sync()

    def test_best_match_comes_first(self):
        results = self.kb.search("How do AI agents plan their actions?", limit=3)

        self.assertEqual(results[0]["metadata"]["source"], "planning.txt")
        for key in ("id", "text", "metadata", "distance"):
            self.assertIn(key, results[0])

    def test_source_filter(self):
        results = self.kb.search("agents", limit=5, source="tools.txt")

        self.assertEqual(set(self.sources(results)), {"tools.txt"})

    def test_category_filter(self):
        results = self.kb.search("agents", limit=5, category="planning")

        self.assertEqual(set(self.sources(results)), {"planning.txt"})

    def test_unknown_source_gives_no_results(self):
        self.assertEqual(self.kb.search("agents", source="memory.txt"), [])

    def test_get_context_names_its_sources(self):
        context = self.kb.get_context("How do AI agents plan?", limit=1)

        self.assertIn("Source: planning.txt", context)
        self.assertIn("Content:", context)


class TestContextBuilder(unittest.TestCase):

    RESULTS = [
        {"text": "Planning splits a goal into actions.",
         "metadata": {"source": "planning.txt", "chunk_index": 0}, "distance": 0.1},
        {"text": "Each action uses a tool.",
         "metadata": {"source": "planning.txt", "chunk_index": 1}, "distance": 0.2},
    ]

    def test_formats_each_result(self):
        context = ContextBuilder().build_context(self.RESULTS)

        self.assertIn("Source: planning.txt\nChunk: 0", context)
        self.assertIn("Each action uses a tool.", context)

    def test_respects_the_character_limit(self):
        context = ContextBuilder().build_context(self.RESULTS, max_characters=100)

        self.assertLessEqual(len(context), 100)
        self.assertNotIn("Each action uses a tool.", context)

    def test_no_results(self):
        self.assertEqual(ContextBuilder().build_context([]), "No relevant knowledge found.")


if __name__ == "__main__":
    unittest.main()

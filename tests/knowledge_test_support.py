"""A knowledge base on temp folders, so tests never touch the real data/."""

import json
import tempfile
import unittest
from pathlib import Path

from knowledge.knowledge_base import KnowledgeBase

SAMPLE_DOCUMENTS = {
    "planning.txt": (
        "AI agent planning is the process of breaking a complex goal into "
        "smaller actions. A planner decides which tools to use and in what "
        "order. Agents revise their plans after evaluating execution results."
    ),
    "tools.txt": (
        "Tools are functions that agents use to perform specific tasks. "
        "They can search for information, process data, or interact with systems."
    ),
    "ai_notes.txt": (
        "Retrieval-Augmented Generation (RAG) gives an agent access to "
        "external documents. Memory lets agents remember past interactions."
    ),
}


SAMPLE_CATEGORIES = {
    "planning.txt": "planning",
    "tools.txt": "tool",
    "ai_notes.txt": "ai",
}


class KnowledgeTestCase(unittest.TestCase):
    """Gives each test `self.kb` over `self.docs`, both in a temp dir."""

    documents = SAMPLE_DOCUMENTS
    categories = SAMPLE_CATEGORIES

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.docs = self.root / "documents"
        self.docs.mkdir()
        for name, text in self.documents.items():
            self.write(name, text)
        self.categories_path = self.root / "categories.json"
        self.write_categories(self.categories)
        self.kb = self.make_kb()

    def make_kb(self, **stores):
        kb = KnowledgeBase(
            folder=str(self.docs),
            data_dir=str(self.root / "data"),
            categories_path=str(self.categories_path),
            **stores,
        )
        # Chroma keeps its files open until closed (matters on Windows).
        self.addCleanup(kb.close)
        return kb

    def write_categories(self, categories):
        self.categories_path.write_text(
            json.dumps({"categories": categories}), encoding="utf-8"
        )

    def write(self, name, text):
        (self.docs / name).write_text(text, encoding="utf-8")

    def sources(self, results):
        return [result["metadata"]["source"] for result in results]

"""Phase 4 step 7: retrieval quality on the sample documents.

Runs the labelled set in retrieval_eval_set.json against temp copies of
knowledge/documents. Baseline (2026-11-28, Chroma default embeddings):
hit@1 0.92, hit@3 1.00, MRR 0.96, related answered 1.00, unrelated
rejected 1.00. The floors leave a little room below that; a drop past them
means a change to chunking, filtering or the documents hurt retrieval.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from core.storage import project_path
from knowledge.knowledge_base import KnowledgeBase
from knowledge.retrieval_eval import evaluate_retrieval, load_eval_set

EVAL_SET = Path(__file__).with_name("retrieval_eval_set.json")

FLOORS = {
    "hit_at_1": 0.8,
    "mrr": 0.9,
    "related_answered": 0.9,
    "unrelated_rejected": 0.8,
}


class TestRetrievalQuality(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls._temp.name)
        documents = root / "documents"
        shutil.copytree(project_path("knowledge", "documents"), documents)
        cls.kb = KnowledgeBase(
            folder=str(documents),
            data_dir=str(root / "data"),
            categories_path=project_path("config", "knowledge_categories.json"),
        )
        cls.kb.sync()
        cls.report = evaluate_retrieval(cls.kb, load_eval_set(EVAL_SET))

    @classmethod
    def tearDownClass(cls):
        cls.kb.close()
        cls._temp.cleanup()

    def test_quality_stays_above_the_floors(self):
        for metric, floor in FLOORS.items():
            with self.subTest(metric=metric):
                self.assertGreaterEqual(
                    self.report[metric], floor,
                    f"{metric} fell to {self.report[metric]:.2f}; misses: {self.report['misses']}",
                )

    def test_every_case_was_measured(self):
        self.assertEqual(self.report["related"], 12)
        self.assertEqual(self.report["unrelated"], 6)


class TestEvaluator(unittest.TestCase):
    """The metrics themselves, on a fake knowledge base."""

    def test_metrics(self):
        class FakeKB:
            def search(self, question, limit):
                order = {"q1": ["a", "b"], "q2": ["b", "a"], "q3": ["c"]}[question]
                return [{"metadata": {"source": s}} for s in order]

            def retrieve(self, question):
                sources = {"q1": ["a#0"], "q2": [], "q3": [], "noise": ["a#0"], "none": []}
                return {"sources": sources[question]}

        report = evaluate_retrieval(FakeKB(), {
            "related": [
                {"question": "q1", "source": "a"},
                {"question": "q2", "source": "a"},
                {"question": "q3", "source": "a"},
            ],
            "unrelated": ["noise", "none"],
        })

        self.assertAlmostEqual(report["hit_at_1"], 1 / 3)
        self.assertAlmostEqual(report["hit_at_3"], 2 / 3)
        self.assertAlmostEqual(report["mrr"], (1 + 0.5 + 0) / 3)
        self.assertAlmostEqual(report["related_answered"], 1 / 3)
        self.assertAlmostEqual(report["unrelated_rejected"], 0.5)
        self.assertEqual(len(report["misses"]), 3)


if __name__ == "__main__":
    unittest.main()

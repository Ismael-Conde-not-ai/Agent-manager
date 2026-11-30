"""Phase 5 step 7: experience retrieval quality (M9).

Runs tests/experience_eval_set.json. Baseline (2026-11-30): before the
ranking change hit@1 0.86, MRR 0.93, duplicate-free 0.86, unrelated
rejected 1.00; after it all four are 1.00.
"""

import datetime
import json
import unittest
from pathlib import Path

from memory.experience_memory import STALE_FAILURE_DAYS, ExperienceMemory
from memory.retrieval_eval import build_store, evaluate_experience_retrieval, load_eval_set
from memory_test_support import MemoryTestCase

EVAL_SET = Path(__file__).with_name("experience_eval_set.json")

FLOORS = {
    "hit_at_1": 0.85,
    "mrr": 0.9,
    "duplicate_free": 1.0,
    "unrelated_rejected": 0.66,
}


class TestQuality(MemoryTestCase):

    def test_quality_stays_above_the_floors(self):
        eval_set = load_eval_set(EVAL_SET)
        report = evaluate_experience_retrieval(
            build_store(eval_set, str(self.dir / "eval.json")), eval_set
        )

        for metric, floor in FLOORS.items():
            with self.subTest(metric=metric):
                self.assertGreaterEqual(
                    report[metric], floor,
                    f"{metric} fell to {report[metric]:.2f}; misses: {report['misses']}",
                )


class TestRanking(MemoryTestCase):

    def store(self, entries):
        now = datetime.datetime.now(datetime.UTC)
        data = []
        for i, entry in enumerate(entries):
            age = entry.pop("age", 1)
            data.append({"id": str(i), "action": "work", "success": True, **entry,
                         "created_at": (now - datetime.timedelta(days=age)).isoformat()})
        # A store lists experiences in the order they were recorded.
        data.sort(key=lambda entry: entry["created_at"])
        path = self.dir / "ranking.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return ExperienceMemory(path=str(path), max_age_days=0)

    def test_old_failure_ranks_below_a_newer_success(self):
        memory = self.store([
            {"goal": "deploy the api server now", "success": False, "age": STALE_FAILURE_DAYS + 5},
            {"goal": "deploy the api", "age": 2},
        ])

        self.assertEqual(memory.search("deploy the api server now")[0]["id"], "1")

    def test_recent_failure_keeps_its_rank(self):
        memory = self.store([
            {"goal": "deploy the api server now", "success": False, "age": 2},
            {"goal": "deploy the api", "age": 1},
        ])

        self.assertEqual(memory.search("deploy the api server now")[0]["id"], "0")

    def test_identical_experiences_fill_one_slot(self):
        same = {"goal": "deploy the api", "result": "ok", "lesson": "check config"}
        memory = self.store([
            {**same, "age": 3}, {**same, "age": 2},
            {"goal": "deploy the api", "result": "failed", "success": False, "age": 4},
        ])

        results = memory.search("deploy the api", limit=3)

        self.assertEqual([r["id"] for r in results], ["1", "2"])


if __name__ == "__main__":
    unittest.main()

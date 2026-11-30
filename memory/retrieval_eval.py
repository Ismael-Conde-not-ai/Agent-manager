"""Measure experience retrieval on a labelled set.

The set is JSON:
    {"experiences": [{"id": "e1", "age_days": 2, ...experience fields}],
     "related": [{"goal": "...", "relevant": ["e1", "e2"]}],
     "unrelated": ["goal", ...]}
Ages are turned into created_at dates relative to now, so the set never
goes stale.
"""

import datetime
import json

from memory.experience_memory import ExperienceMemory

_CONTENT_FIELDS = ("goal", "action", "success", "result", "error", "lesson")


def load_eval_set(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def build_store(eval_set, path):
    """An ExperienceMemory at path holding the set's experiences, oldest first."""
    now = datetime.datetime.now(datetime.UTC)
    entries = []
    for item in sorted(eval_set["experiences"], key=lambda e: -e["age_days"]):
        entry = {k: v for k, v in item.items() if k != "age_days"}
        entry["created_at"] = (now - datetime.timedelta(days=item["age_days"])).isoformat()
        entries.append(entry)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(entries, file)
    return ExperienceMemory(path=path, max_age_days=0)


def evaluate_experience_retrieval(memory, eval_set, k=3):
    """hit@1 and MRR on related goals, how many top-k lists hold no two
    identical experiences, and how many unrelated goals get nothing."""
    related = eval_set.get("related", [])
    unrelated = eval_set.get("unrelated", [])
    hits_at_1 = 0
    reciprocal_ranks = []
    duplicate_free = 0
    misses = []

    for case in related:
        results = memory.search(case["goal"], limit=k)
        ids = [result["id"] for result in results]
        relevant = set(case["relevant"])
        rank = next((i + 1 for i, item in enumerate(ids) if item in relevant), None)
        hits_at_1 += rank == 1
        reciprocal_ranks.append(1 / rank if rank else 0.0)
        contents = [tuple(str(r.get(f)) for f in _CONTENT_FIELDS) for r in results]
        duplicate_free += len(set(contents)) == len(contents)
        if rank != 1 or len(set(contents)) != len(contents):
            misses.append({"goal": case["goal"], "expected": case["relevant"], "got": ids})

    rejected = 0
    for goal in unrelated:
        results = memory.search(goal, limit=k)
        if results:
            misses.append({"goal": goal, "expected": [], "got": [r["id"] for r in results]})
        else:
            rejected += 1

    def rate(count, total):
        return count / total if total else None

    return {
        "related": len(related),
        "unrelated": len(unrelated),
        "hit_at_1": rate(hits_at_1, len(related)),
        "mrr": rate(sum(reciprocal_ranks), len(related)),
        "duplicate_free": rate(duplicate_free, len(related)),
        "unrelated_rejected": rate(rejected, len(unrelated)),
        "misses": misses,
    }

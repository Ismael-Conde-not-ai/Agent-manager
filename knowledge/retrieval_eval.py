"""Measure retrieval quality on a labelled set of questions.

The set is JSON: {"related": [{"question": ..., "source": "planning.txt"}],
"unrelated": ["question", ...]}. Related questions should find their source
first; unrelated ones should get no knowledge under the relevance cut-off.
"""

import json


def load_eval_set(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def evaluate_retrieval(knowledge_base, eval_set, k=3):
    """Return hit@1, hit@k and MRR on related questions, how many of them
    still reach their source through the relevance cut-off (answered), the
    rejection rate on unrelated ones, and the misses for inspection."""
    related = eval_set.get("related", [])
    unrelated = eval_set.get("unrelated", [])

    hits_at_1 = hits_at_k = answered = 0
    reciprocal_ranks = []
    misses = []
    for case in related:
        # Ranking quality is measured without the cut-off.
        results = knowledge_base.search(case["question"], limit=k)
        ranked = [result["metadata"].get("source") for result in results]
        rank = ranked.index(case["source"]) + 1 if case["source"] in ranked else None
        hits_at_1 += rank == 1
        hits_at_k += rank is not None
        reciprocal_ranks.append(1 / rank if rank else 0.0)
        used = [label.split("#")[0] for label in knowledge_base.retrieve(case["question"])["sources"]]
        answered += case["source"] in used
        if rank != 1:
            misses.append({"question": case["question"], "expected": case["source"], "got": ranked})

    rejected = 0
    for question in unrelated:
        if not knowledge_base.retrieve(question)["sources"]:
            rejected += 1
        else:
            misses.append({"question": question, "expected": None})

    def rate(count, total):
        return count / total if total else None

    return {
        "related": len(related),
        "unrelated": len(unrelated),
        "hit_at_1": rate(hits_at_1, len(related)),
        f"hit_at_{k}": rate(hits_at_k, len(related)),
        "mrr": rate(sum(reciprocal_ranks), len(related)),
        "related_answered": rate(answered, len(related)),
        "unrelated_rejected": rate(rejected, len(unrelated)),
        "misses": misses,
    }

"""Phase 4 step 5: relevance cut-off, duplicates and sources (K7, K8)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import os
import unittest
from unittest.mock import Mock, patch

from agents.research_agent import ResearchAgent
from api.server import app
from core.contracts import ResearchResult
from core.limits import rag_max_distance
from core.orchestrator import Orchestrator
from knowledge_test_support import SAMPLE_DOCUMENTS, KnowledgeTestCase

NO_KNOWLEDGE = "No relevant knowledge found."


class TestMaxDistanceSetting(unittest.TestCase):

    def test_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(rag_max_distance(), 1.6)

    def test_zero_disables(self):
        with patch.dict(os.environ, {"AGENT_RAG_MAX_DISTANCE": "0"}):
            self.assertIsNone(rag_max_distance())


class TestRelevanceCutOff(KnowledgeTestCase):

    def setUp(self):
        super().setUp()
        self.kb.sync()

    def test_unrelated_question_gets_no_knowledge(self):
        for query in ("recipe for chocolate cake", "Who won the 1998 world cup?"):
            with self.subTest(query=query):
                retrieved = self.kb.retrieve(query)
                self.assertEqual(retrieved["context"], NO_KNOWLEDGE)
                self.assertEqual(retrieved["sources"], [])

    def test_related_question_still_gets_its_document(self):
        retrieved = self.kb.retrieve("How do AI agents plan?")

        self.assertIn("planning.txt", retrieved["context"])
        self.assertTrue(retrieved["sources"][0].startswith("planning.txt#0@"))

    def test_cut_off_can_be_disabled(self):
        with patch.dict(os.environ, {"AGENT_RAG_MAX_DISTANCE": "0"}):
            retrieved = self.kb.retrieve("recipe for chocolate cake")

        self.assertEqual(len(retrieved["sources"]), 3)

    def test_explicit_max_distance_wins(self):
        retrieved = self.kb.retrieve("recipe for chocolate cake", max_distance=10)

        self.assertEqual(len(retrieved["sources"]), 3)

    def test_get_context_applies_the_cut_off(self):
        self.assertEqual(self.kb.get_context("capital of France"), NO_KNOWLEDGE)


class TestDuplicates(KnowledgeTestCase):

    documents = {
        **SAMPLE_DOCUMENTS,
        "copy_a.txt": "Agents plan by breaking a goal into steps.",
        "copy_b.txt": "Agents  plan by breaking a goal into steps.",
    }

    def test_same_text_fills_one_slot(self):
        self.kb.sync()

        retrieved = self.kb.retrieve("How do agents break a goal into steps?", limit=3)

        files = [label.split("#")[0] for label in retrieved["sources"]]
        self.assertEqual(len([f for f in files if f.startswith("copy_")]), 1)
        self.assertEqual(len(files), 3)


class TestSources(KnowledgeTestCase):

    def setUp(self):
        super().setUp()
        self.kb.sync()

    def test_sources_name_file_chunk_and_version(self):
        planning_hash = self.kb.registry.get("planning.txt")["file_hash"]

        retrieved = self.kb.retrieve("How do AI agents plan?", limit=1)

        self.assertEqual(retrieved["sources"], [f"planning.txt#0@{planning_hash[:8]}"])

    def test_only_chunks_in_the_context_are_listed(self):
        retrieved = self.kb.retrieve("agents", limit=3, max_characters=300, max_distance=10)

        self.assertEqual(len(retrieved["sources"]), 1)
        self.assertLessEqual(len(retrieved["context"]), 300)

    def test_context_holds_whole_chunks(self):
        retrieved = self.kb.retrieve("agents", limit=3, max_characters=450, max_distance=10)

        for result in retrieved["results"]:
            self.assertIn(result["text"], retrieved["context"])


class TestResearchSources(KnowledgeTestCase):

    def setUp(self):
        super().setUp()
        self.kb.sync()

    def test_research_returns_its_sources(self):
        with patch("agents.research_agent.geminiAI", return_value=" Answer. ") as llm:
            result = ResearchAgent(knowledge_base=self.kb).research("How do AI agents plan?")

        self.assertIsInstance(result, ResearchResult)
        self.assertEqual(str(result), "Answer.")
        self.assertTrue(result.sources[0].startswith("planning.txt#0@"))
        self.assertIn(SAMPLE_DOCUMENTS["planning.txt"], llm.call_args.args[0])

    async def run_workflow(self, research_value):
        research = Mock()
        research.research.return_value = research_value
        planner = Mock()
        planner.create_plan.return_value = "plan"
        planner.parse_plan.return_value = []
        planner.validate_plan.return_value = (False, "empty plan")
        orchestrator = Orchestrator(agents={
            "ResearchAgent": research, "PlannerAgent": planner,
            "ExecutorAgent": Mock(), "EvaluatorAgent": Mock(),
        })
        return await orchestrator.run("goal", agent=Mock(), max_retries=1)

    def test_workflow_result_keeps_the_sources(self):
        import asyncio

        result = asyncio.run(self.run_workflow(
            ResearchResult(text="evidence", sources=["planning.txt#0@abcd1234"])
        ))
        plain = asyncio.run(self.run_workflow("plain text research"))

        self.assertEqual(result.research.sources, ["planning.txt#0@abcd1234"])
        self.assertEqual(plain.research.text, "plain text research")
        self.assertEqual(plain.research.sources, [])

    def test_research_route_keeps_result_a_string(self):
        value = ResearchResult(text="Answer.", sources=["tools.txt#0@abcd1234"])
        with patch("api.server.research_agent.research", return_value=value):
            with make_client(app) as client:
                body = client.post("/research", params={"query": "q"}).json()

        self.assertEqual(body["result"], "Answer.")
        self.assertEqual(body["sources"], ["tools.txt#0@abcd1234"])


if __name__ == "__main__":
    unittest.main()

"""Phase 7 step 3: temporary LLM errors are retried (P3)."""

import os
import unittest
from unittest.mock import Mock, patch

import httpx
import ollama
from google.genai import errors as genai_errors

from agents.evaluator_agent import EvaluatorAgent
from agents.planner_agent import PlannerAgent
from agents.research_agent import ResearchAgent
from api import api_client
from api.api_client import is_transient_llm_error
from core.exceptions import AgentError
from core.metrics import metrics


def server_error():
    return genai_errors.ServerError(503, {"error": {"code": 503, "message": "high demand",
                                                   "status": "UNAVAILABLE"}})


def client_error(code):
    return genai_errors.ClientError(code, {"error": {"code": code, "message": "x", "status": "X"}})


class RetryTestCase(unittest.TestCase):

    def setUp(self):
        metrics.reset()
        for patcher in (patch.object(api_client, "LLM_RETRY_DELAYS", (0, 0, 0)),
                        patch.dict(os.environ, {"AGENT_LLM_MAX_ATTEMPTS": "3"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def gemini(self, *outcomes):
        """Patch the Gemini client to raise or return each outcome in turn."""
        client = Mock()
        client.models.generate_content.side_effect = [
            outcome if isinstance(outcome, Exception) else Mock(text=outcome)
            for outcome in outcomes
        ]
        patcher = patch.object(api_client, "_gemini_client", return_value=client)
        patcher.start()
        self.addCleanup(patcher.stop)
        return client.models.generate_content

    def counts(self, name):
        return {e["labels"].get("outcome", e["labels"].get("error")): e["count"]
                for e in metrics.snapshot()["metrics"].get(name, [])}


class TestRetry(RetryTestCase):

    def test_overload_then_success(self):
        calls = self.gemini(server_error(), "answer")

        with self.assertLogs("agent.llm", "INFO") as logs:
            self.assertEqual(api_client.geminiAI("prompt"), "answer")

        self.assertEqual(calls.call_count, 2)
        self.assertIn("attempt 1 of 3, retrying", logs.output[0])
        self.assertEqual(self.counts("llm_calls"), {"error:ServerError": 1, "ok": 1})
        self.assertEqual(self.counts("llm_retries"), {"ServerError": 1})

    def test_rate_limit_is_retried(self):
        calls = self.gemini(client_error(429), "answer")

        self.assertEqual(api_client.geminiAI("prompt"), "answer")
        self.assertEqual(calls.call_count, 2)

    def test_gives_up_after_the_last_attempt(self):
        calls = self.gemini(server_error(), server_error(), server_error())

        with self.assertRaises(genai_errors.ServerError):
            api_client.geminiAI("prompt")
        self.assertEqual(calls.call_count, 3)

    def test_permanent_errors_are_not_retried(self):
        calls = self.gemini(client_error(400))

        with self.assertRaises(genai_errors.ClientError):
            api_client.geminiAI("prompt")
        self.assertEqual(calls.call_count, 1)

    def test_attempts_are_configurable(self):
        calls = self.gemini(server_error())

        with patch.dict(os.environ, {"AGENT_LLM_MAX_ATTEMPTS": "1"}):
            with self.assertRaises(genai_errors.ServerError):
                api_client.geminiAI("prompt")
        self.assertEqual(calls.call_count, 1)


class TestTransient(unittest.TestCase):

    def test_classification(self):
        transient = [server_error(), client_error(429), httpx.ReadTimeout("slow"),
                     httpx.ConnectError("down"), TimeoutError(), ConnectionResetError(),
                     ollama.ResponseError("busy", 503)]
        permanent = [client_error(400), client_error(401), ValueError("x"),
                     RuntimeError("client has been closed"), ollama.ResponseError("bad", 400)]
        for error in transient:
            with self.subTest(error=repr(error)):
                self.assertTrue(is_transient_llm_error(error))
        for error in permanent:
            with self.subTest(error=repr(error)):
                self.assertFalse(is_transient_llm_error(error))


class TestAgentsMarkRetryable(RetryTestCase):

    def assert_retryable(self, run, expected):
        with self.assertRaises(AgentError) as context:
            run()
        self.assertIs(context.exception.retryable, expected)

    def test_research(self):
        knowledge = Mock()
        knowledge.retrieve.return_value = {"context": "c", "sources": []}
        agent = ResearchAgent(knowledge_base=knowledge)

        self.gemini(server_error(), server_error(), server_error())
        self.assert_retryable(lambda: agent.research("q"), True)
        self.gemini(client_error(400))
        self.assert_retryable(lambda: agent.research("q"), False)

    def test_planner_and_evaluator(self):
        memory = Mock()
        memory.search_experiences.return_value = []
        memory.get_persistent_memories.return_value = {}
        planner = PlannerAgent(memory_manager=memory)

        self.gemini(server_error(), server_error(), server_error())
        self.assert_retryable(lambda: planner.create_plan("goal"), True)
        self.gemini(server_error(), server_error(), server_error())
        self.assert_retryable(
            lambda: EvaluatorAgent().evaluate("goal", "research", "plan", "execution"), True
        )


if __name__ == "__main__":
    unittest.main()

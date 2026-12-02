"""Phase 7 step 4: status notices failing LLM calls; the workflow response
carries its workflow id and research sources (P4, P5)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from google.genai import errors as genai_errors

from api import api_client
from api.server import app
from api.status import build_status
from core.contracts import ResearchResult, WorkflowResult

LEGACY_KEYS = {"success", "goal", "research", "attempts", "total_attempts",
               "plan", "execution", "evaluation", "error"}


def bad_request():
    return genai_errors.ClientError(400, {"error": {"code": 400, "message": "x", "status": "X"}})


class TestLlmFailingStatus(unittest.TestCase):

    def setUp(self):
        api_client._recent_outcomes.clear()
        self.addCleanup(api_client._recent_outcomes.clear)
        self.client = Mock()
        patcher = patch.object(api_client, "_gemini_client", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, outcome):
        if isinstance(outcome, Exception):
            self.client.models.generate_content.side_effect = outcome
            with self.assertRaises(type(outcome)):
                api_client.geminiAI("p")
        else:
            self.client.models.generate_content.side_effect = None
            self.client.models.generate_content.return_value = Mock(text=outcome)
            api_client.geminiAI("p")

    def status(self):
        application = Mock()
        application.manager.mcp_manager.server_status.return_value = []
        application.knowledge_base.last_sync = None
        application.knowledge_base.syncing = False
        application.memory_manager.experience.count.return_value = 0
        application.memory_manager.persistent_memory_count.return_value = 0
        with patch.dict(os.environ, {"GEMINI_API_KEY": "set"}):
            return build_status(application, SimpleNamespace(), data_dir="none")

    def test_five_failures_in_a_row_degrade_the_status(self):
        for _ in range(5):
            self.call(bad_request())

        status = self.status()

        self.assertEqual(status["status"], "degraded")
        self.assertIn("The last 5 LLM calls all failed (last error: ClientError)", status["reasons"])
        self.assertTrue(status["checks"]["llm"]["recent_calls_failing"])

    def test_one_success_among_them_is_fine(self):
        for outcome in (bad_request(), bad_request(), "ok", bad_request(), bad_request()):
            self.call(outcome)

        self.assertEqual(self.status()["status"], "ok")

    def test_too_few_calls_say_nothing(self):
        for _ in range(4):
            self.call(bad_request())

        self.assertIsNone(api_client.recent_llm_failure())


class TestWorkflowResponse(unittest.TestCase):

    def result(self):
        return WorkflowResult(
            success=True, goal="g", workflow_id="wf-123",
            research=ResearchResult(text="r", sources=["planning.txt#0@abcd1234"]),
        )

    def test_legacy_dict_keeps_its_fields_and_adds_two(self):
        legacy = self.result().to_legacy_dict()

        self.assertEqual(set(legacy), LEGACY_KEYS | {"workflow_id", "research_sources"})
        self.assertEqual(legacy["workflow_id"], "wf-123")
        self.assertEqual(legacy["research_sources"], ["planning.txt#0@abcd1234"])
        self.assertEqual(WorkflowResult(success=False, goal="g").to_legacy_dict()["research_sources"], [])

    def test_route_returns_them(self):
        client = make_client(app)
        client.post("/agent/create")

        with patch("api.server.orchestrator.run", AsyncMock(return_value=self.result())):
            body = client.post("/workflow/full", params={"goal": "g"}).json()

        self.assertEqual(body["workflow_id"], "wf-123")
        self.assertEqual(body["research_sources"], ["planning.txt#0@abcd1234"])


if __name__ == "__main__":
    unittest.main()

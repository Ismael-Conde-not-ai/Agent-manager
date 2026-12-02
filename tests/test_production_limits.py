"""Phase 7 step 5: settings warnings and the new limits (P6, P7, P8).

- invalid AGENT_* values are listed, logged at startup and reported in
  /system/status instead of being ignored silently;
- a workflow has an overall timeout (AGENT_WORKFLOW_TIMEOUT_SECONDS);
- workflows running at once are capped (AGENT_MAX_CONCURRENT_WORKFLOWS);
- request bodies are capped (AGENT_MAX_BODY_BYTES).
"""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import asyncio
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from api.server import _log_invalid_settings, app
from api.status import build_status
from core.contracts import ErrorCategory, ErrorInfo, WorkflowResult
from core.exceptions import WorkflowBusyError
from core.limits import (
    NUMERIC_SETTINGS,
    invalid_settings,
    max_body_bytes,
    max_concurrent_workflows,
    workflow_timeout_seconds,
)
from core.logger import logger
from core.orchestrator import Orchestrator

CLEAN_ENV = {
    key: value for key, value in os.environ.items()
    if not key.startswith("AGENT_")
}


class TestInvalidSettings(unittest.TestCase):

    def test_clean_environment_has_none(self):
        with patch.dict(os.environ, CLEAN_ENV, clear=True):
            self.assertEqual(invalid_settings(), [])

    def test_valid_values_are_not_reported(self):
        env = {
            "AGENT_MCP_TIMEOUT_SECONDS": "12.5",
            "AGENT_RATE_LIMIT_PER_MINUTE": "0",
            "AGENT_RAG_SYNC_ON_STARTUP": "off",
            "AGENT_LOG_FORMAT": "JSON",
            "AGENT_WORKFLOW_TIMEOUT_SECONDS": " ",
        }
        with patch.dict(os.environ, {**CLEAN_ENV, **env}, clear=True):
            self.assertEqual(invalid_settings(), [])

    def test_each_kind_of_typo_is_reported_with_its_default(self):
        env = {
            "AGENT_MCP_TIMEOUT_SECONDS": "abc",
            "AGENT_RATE_LIMIT_PER_MINUTE": "-5",
            "AGENT_RAG_MAX_DISTANCE": "1,6",
            "AGENT_LLM_TIMEOUT_SECONDS": "0",
            "AGENT_MAX_INPUT_CHARS": "nan",
            "AGENT_RAG_SYNC_ON_STARTUP": "maybe",
            "AGENT_LOG_FORMAT": "xml",
        }
        with patch.dict(os.environ, {**CLEAN_ENV, **env}, clear=True):
            problems = {item["name"]: item for item in invalid_settings()}

        self.assertEqual(set(problems), set(env))
        self.assertEqual(problems["AGENT_MCP_TIMEOUT_SECONDS"]["reason"], "not a number")
        self.assertEqual(problems["AGENT_MCP_TIMEOUT_SECONDS"]["default_used"], 30)
        self.assertEqual(problems["AGENT_RATE_LIMIT_PER_MINUTE"]["reason"], "negative")
        self.assertEqual(problems["AGENT_RAG_MAX_DISTANCE"]["value"], "1,6")
        self.assertEqual(problems["AGENT_LLM_TIMEOUT_SECONDS"]["reason"], "must be greater than 0")
        self.assertEqual(problems["AGENT_MAX_INPUT_CHARS"]["reason"], "not a finite number")
        self.assertEqual(problems["AGENT_LOG_FORMAT"]["default_used"], "text")

    def test_long_values_are_cut(self):
        with patch.dict(os.environ, {**CLEAN_ENV, "AGENT_MAX_BODY_BYTES": "x" * 500}, clear=True):
            (problem,) = invalid_settings()
        self.assertEqual(len(problem["value"]), 50)

    def test_startup_logs_each_invalid_setting(self):
        env = {**CLEAN_ENV, "AGENT_MCP_TIMEOUT_SECONDS": "abc"}
        with patch.dict(os.environ, env, clear=True), self.assertLogs(logger, "WARNING") as logs:
            _log_invalid_settings()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("AGENT_MCP_TIMEOUT_SECONDS='abc' (not a number); using the default 30", logs.output[0])

    def test_every_setting_has_a_valid_default(self):
        for name, (default, allow_zero) in NUMERIC_SETTINGS.items():
            self.assertGreaterEqual(default, 0, name)
            if default == 0:
                self.assertTrue(allow_zero, name)


class TestNewLimitSettings(unittest.TestCase):

    def test_defaults(self):
        with patch.dict(os.environ, CLEAN_ENV, clear=True):
            self.assertEqual(workflow_timeout_seconds(), 300)
            self.assertEqual(max_concurrent_workflows(), 4)
            self.assertEqual(max_body_bytes(), 1024 * 1024)

    def test_zero_disables(self):
        env = {
            **CLEAN_ENV,
            "AGENT_WORKFLOW_TIMEOUT_SECONDS": "0",
            "AGENT_MAX_CONCURRENT_WORKFLOWS": "0",
            "AGENT_MAX_BODY_BYTES": "0",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertIsNone(workflow_timeout_seconds())
            self.assertIsNone(max_concurrent_workflows())
            self.assertIsNone(max_body_bytes())


class TestStatusReportsSettings(unittest.TestCase):

    def status(self, env):
        application = Mock()
        application.manager.mcp_manager.server_status.return_value = []
        application.knowledge_base.last_sync = None
        application.knowledge_base.syncing = False
        application.memory_manager.experience.count.return_value = 0
        application.memory_manager.persistent_memory_count.return_value = 0
        application.orchestrator.active_workflows = 2
        state = SimpleNamespace(started_at=time.time(), data_lock_held=True)
        with patch.dict(os.environ, {**CLEAN_ENV, "GEMINI_API_KEY": "k", **env}, clear=True):
            return build_status(application, state, data_dir=os.devnull + "-none")

    def test_a_typo_makes_status_degraded_and_names_it(self):
        status = self.status({"AGENT_MCP_TIMEOUT_SECONDS": "abc"})

        self.assertEqual(status["status"], "degraded")
        self.assertIn(
            "Invalid settings ignored, defaults used: AGENT_MCP_TIMEOUT_SECONDS",
            status["reasons"],
        )
        self.assertEqual(
            status["checks"]["settings"]["invalid"][0]["name"],
            "AGENT_MCP_TIMEOUT_SECONDS",
        )

    def test_workflow_limits_are_shown(self):
        status = self.status({})

        self.assertEqual(status["status"], "ok")
        self.assertEqual(
            status["checks"]["workflows"],
            {"running": 2, "max_concurrent": 4, "timeout_seconds": 300,
             "max_body_bytes": 1024 * 1024},
        )


def make_orchestrator(execute):
    """An orchestrator whose executor runs `execute` (an async function)."""
    research, planner, executor, evaluator = Mock(), Mock(), Mock(), Mock()
    research.research.return_value = "Research evidence."
    planner.create_plan.return_value = "plan"
    planner.parse_plan.return_value = [
        {"step": 1, "action": "work", "description": "Do it."}
    ]
    planner.validate_plan.return_value = (True, None)
    executor.execute_plan = AsyncMock(side_effect=execute)
    evaluator.evaluate.return_value = {"success": True, "evaluation": "Done."}
    return Orchestrator(
        research_agent=research,
        planner_agent=planner,
        executor_agent=executor,
        evaluator_agent=evaluator,
    )


async def quick_execution(*args, **kwargs):
    return {"success": True, "results": [{"success": True, "action": "work", "result": "ok"}]}


class TestWorkflowTimeout(unittest.IsolatedAsyncioTestCase):

    async def test_a_slow_workflow_is_stopped(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(10)

        orchestrator = make_orchestrator(slow)
        started = time.monotonic()
        with patch.dict(os.environ, {"AGENT_WORKFLOW_TIMEOUT_SECONDS": "0.2"}):
            result = await orchestrator.run("goal", Mock())

        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(result.success)
        self.assertEqual(result.error.code, "workflow_timeout")
        self.assertFalse(result.error.retryable)
        self.assertEqual(result.error.details, {"timeout_seconds": 0.2})
        self.assertIsNotNone(result.workflow_id)
        self.assertEqual(orchestrator.active_workflows, 0)

    async def test_a_workflow_under_the_limit_finishes(self):
        async def a_little_slow(*args, **kwargs):
            await asyncio.sleep(0.05)
            return await quick_execution()

        orchestrator = make_orchestrator(a_little_slow)
        with patch.dict(os.environ, {"AGENT_WORKFLOW_TIMEOUT_SECONDS": "5"}):
            result = await orchestrator.run("goal", Mock())

        self.assertTrue(result.success, result.error)

    async def test_timeout_zero_disables(self):
        orchestrator = make_orchestrator(quick_execution)
        with patch.dict(os.environ, {"AGENT_WORKFLOW_TIMEOUT_SECONDS": "0"}):
            result = await orchestrator.run("goal", Mock())
        self.assertTrue(result.success)

    async def test_a_timeout_from_inside_is_not_mistaken_for_the_deadline(self):
        orchestrator = make_orchestrator(quick_execution)
        with patch.object(orchestrator, "_run", AsyncMock(side_effect=TimeoutError("inner"))):
            with self.assertRaisesRegex(TimeoutError, "inner"):
                await orchestrator.run("goal", Mock())
        self.assertEqual(orchestrator.active_workflows, 0)


class TestConcurrentWorkflows(unittest.IsolatedAsyncioTestCase):

    async def test_beyond_the_limit_is_busy_until_one_finishes(self):
        release = asyncio.Event()

        async def blocked(*args, **kwargs):
            await release.wait()
            return await quick_execution()

        orchestrator = make_orchestrator(blocked)
        with patch.dict(os.environ, {"AGENT_MAX_CONCURRENT_WORKFLOWS": "2"}):
            running = [
                asyncio.create_task(orchestrator.run("goal", Mock()))
                for _ in range(2)
            ]
            while orchestrator.active_workflows < 2:
                await asyncio.sleep(0.01)

            with self.assertRaises(WorkflowBusyError) as caught:
                await orchestrator.run("goal", Mock())
            self.assertEqual(caught.exception.code, "workflow_busy")
            self.assertTrue(caught.exception.retryable)

            release.set()
            results = await asyncio.gather(*running)
            self.assertTrue(all(result.success for result in results))
            self.assertEqual(orchestrator.active_workflows, 0)

            third = await orchestrator.run("goal", Mock())
            self.assertTrue(third.success)

    async def test_a_failing_workflow_frees_its_slot(self):
        orchestrator = make_orchestrator(quick_execution)
        with patch.object(orchestrator, "_run", AsyncMock(side_effect=RuntimeError("boom"))):
            with self.assertRaises(RuntimeError):
                await orchestrator.run("goal", Mock())
        self.assertEqual(orchestrator.active_workflows, 0)

    async def test_zero_disables(self):
        release = asyncio.Event()

        async def blocked(*args, **kwargs):
            await release.wait()
            return await quick_execution()

        orchestrator = make_orchestrator(blocked)
        with patch.dict(os.environ, {"AGENT_MAX_CONCURRENT_WORKFLOWS": "0"}):
            running = [
                asyncio.create_task(orchestrator.run("goal", Mock()))
                for _ in range(6)
            ]
            while orchestrator.active_workflows < 6:
                await asyncio.sleep(0.01)
            release.set()
            await asyncio.gather(*running)


class TestWorkflowRouteLimits(unittest.TestCase):

    def setUp(self):
        self.client = make_client(app)
        self.client.post("/agent/create")

    def test_busy_answers_503_with_retry_after(self):
        busy = AsyncMock(side_effect=WorkflowBusyError("Too many workflows are running. Try again later."))
        with patch("api.server.orchestrator.run", busy):
            response = self.client.post("/workflow/full", params={"goal": "g"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "5")
        self.assertEqual(response.json()["error"]["code"], "workflow_busy")
        self.assertIn("Too many workflows", response.json()["error"]["message"])

    def test_timeout_answers_504(self):
        result = WorkflowResult(
            success=False,
            goal="g",
            error=ErrorInfo(
                code="workflow_timeout",
                message="The workflow did not finish within 300 seconds.",
                category=ErrorCategory.EXECUTION,
            ),
            workflow_id="wf-1",
        )
        with patch("api.server.orchestrator.run", AsyncMock(return_value=result)):
            response = self.client.post("/workflow/full", params={"goal": "g"})

        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["workflow_id"], "wf-1")


class TestBodySizeLimit(unittest.TestCase):

    def setUp(self):
        self.client = make_client(app)
        env = patch.dict(os.environ, {"AGENT_MAX_BODY_BYTES": "100"})
        env.start()
        self.addCleanup(env.stop)

    def put(self, **kwargs):
        return self.client.put("/memory/persistent/limit_test", **kwargs)

    def test_declared_length_over_the_limit_is_refused(self):
        response = self.put(content=b'{"value": "' + b"x" * 200 + b'"}',
                            headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        self.assertIn("at most 100 bytes", response.json()["detail"])

    def test_exactly_at_the_limit_is_accepted(self):
        body = b'{"value": "' + b"x" * 87 + b'"}'
        self.assertEqual(len(body), 100)
        with patch("api.server.application.memory_manager.remember_persistently") as store:
            response = self.put(content=body, headers={"Content-Type": "application/json"})
        self.assertNotEqual(response.status_code, 413, response.text)
        store.assert_called_once()

    def test_one_byte_over_the_limit_is_refused(self):
        body = b'{"value": "' + b"x" * 88 + b'"}'
        self.assertEqual(len(body), 101)
        response = self.put(content=body, headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)

    def test_a_chunked_body_over_the_limit_is_refused(self):
        def chunks():
            for _ in range(5):
                yield b"x" * 50

        response = self.put(content=chunks(), headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)

    def test_zero_disables(self):
        with patch.dict(os.environ, {"AGENT_MAX_BODY_BYTES": "0"}), \
                patch("api.server.application.memory_manager.remember_persistently"):
            response = self.put(json={"value": "x" * 500})
        self.assertNotEqual(response.status_code, 413)

    def test_requests_without_a_body_are_unaffected(self):
        self.assertEqual(self.client.get("/system/health").status_code, 200)


if __name__ == "__main__":
    unittest.main()

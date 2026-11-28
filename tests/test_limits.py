from api_test_support import make_client  # noqa: I001

import asyncio
import os
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import api.api_client as api_client
from api.limits import SlidingWindowRateLimiter, rate_limiter
from api.server import app
from core.contracts import EvaluationResult, ExecutionResult
from core.limits import (
    llm_timeout_seconds,
    max_input_chars,
    rate_limit_per_minute,
)
from core.orchestrator import Orchestrator
from integrations.client import MCPClient


class TestLimitSettings(unittest.TestCase):

    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(llm_timeout_seconds(), 60)
            self.assertEqual(max_input_chars(), 2000)
            self.assertEqual(rate_limit_per_minute(), 30)

    def test_invalid_values_fall_back_to_defaults(self):
        with patch.dict(
            os.environ,
            {"AGENT_LLM_TIMEOUT_SECONDS": "abc", "AGENT_MAX_INPUT_CHARS": "-5"},
        ):
            self.assertEqual(llm_timeout_seconds(), 60)
            self.assertEqual(max_input_chars(), 2000)

    def test_rate_limit_zero_disables(self):
        with patch.dict(os.environ, {"AGENT_RATE_LIMIT_PER_MINUTE": "0"}):
            self.assertEqual(rate_limit_per_minute(), 0)


class TestSlidingWindowRateLimiter(unittest.TestCase):

    def test_blocks_after_limit_and_recovers(self):
        now = [0.0]
        limiter = SlidingWindowRateLimiter(window_seconds=60, clock=lambda: now[0])

        self.assertIsNone(limiter.check("a", 2))
        self.assertIsNone(limiter.check("a", 2))
        self.assertAlmostEqual(limiter.check("a", 2), 60)
        self.assertIsNone(limiter.check("b", 2))

        now[0] = 60.0
        self.assertIsNone(limiter.check("a", 2))

    def test_zero_limit_never_blocks(self):
        limiter = SlidingWindowRateLimiter()
        for _ in range(100):
            self.assertIsNone(limiter.check("a", 0))


class TestApiLimits(unittest.TestCase):

    def setUp(self):
        rate_limiter.reset()
        self.addCleanup(rate_limiter.reset)
        self.client = make_client(app)

    def test_expensive_route_returns_429_over_limit(self):
        with patch.dict(os.environ, {"AGENT_RATE_LIMIT_PER_MINUTE": "2"}):
            codes = [
                self.client.post("/mcp/tools/missing.tool", json={}).status_code
                for _ in range(3)
            ]

        self.assertEqual(codes[:2], [404, 404])
        self.assertEqual(codes[2], 429)

    def test_429_carries_retry_after(self):
        with patch.dict(os.environ, {"AGENT_RATE_LIMIT_PER_MINUTE": "1"}):
            self.client.post("/mcp/tools/missing.tool", json={})
            response = self.client.post("/mcp/tools/missing.tool", json={})

        self.assertEqual(response.status_code, 429)
        self.assertGreaterEqual(int(response.headers["retry-after"]), 1)

    def test_goal_too_long_is_rejected_before_any_llm_call(self):
        with patch.dict(os.environ, {"AGENT_MAX_INPUT_CHARS": "10"}), patch(
            "api.server.planner_agent.create_plan"
        ) as create_plan:
            response = self.client.post("/plan", params={"goal": "x" * 11})

        self.assertEqual(response.status_code, 422)
        create_plan.assert_not_called()

    def test_blank_query_is_rejected(self):
        response = self.client.post("/research", params={"query": "   "})

        self.assertEqual(response.status_code, 422)

    def test_oversized_tool_arguments_are_rejected(self):
        with patch.dict(os.environ, {"AGENT_MAX_TOOL_ARGUMENT_BYTES": "50"}):
            response = self.client.post(
                "/mcp/tools/any.tool",
                json={"text": "x" * 100},
            )

        self.assertEqual(response.status_code, 413)


class TestTimeouts(unittest.IsolatedAsyncioTestCase):

    def test_gemini_client_gets_timeout_in_milliseconds(self):
        with patch.dict(os.environ, {"AGENT_LLM_TIMEOUT_SECONDS": "12"}), patch(
            "api.api_client.genai.Client"
        ) as client_class:
            client_class.return_value.models.generate_content.return_value = (
                MagicMock(text="ok")
            )
            self.assertEqual(api_client.geminiAI("hi"), "ok")

        http_options = client_class.call_args.kwargs["http_options"]
        self.assertEqual(http_options.timeout, 12000)

    async def test_mcp_call_tool_passes_read_timeout(self):
        client = MCPClient("server")
        client.session = MagicMock()
        client.session.call_tool = AsyncMock(return_value="result")
        client._connected = True

        with patch.dict(os.environ, {"AGENT_MCP_TIMEOUT_SECONDS": "7"}):
            await client.call_tool("tool", {"a": 1})

        self.assertEqual(
            client.session.call_tool.call_args.kwargs["read_timeout_seconds"],
            7,
        )


class TestOrchestratorDoesNotBlockLoop(unittest.IsolatedAsyncioTestCase):

    async def test_sync_research_runs_off_the_event_loop(self):
        research = MagicMock()
        research.research.side_effect = lambda goal: time.sleep(0.3) or "r"
        planner = MagicMock()
        planner.create_plan.return_value = (
            '[{"step": 1, "action": "work", "description": "a"},'
            ' {"step": 2, "action": "rest", "description": "b"}]'
        )
        planner.parse_plan.side_effect = lambda text: __import__("json").loads(text)
        planner.validate_plan.return_value = (True, None)
        executor = MagicMock()
        executor.execute_plan = AsyncMock(
            return_value=ExecutionResult(success=True)
        )
        evaluator = MagicMock()
        evaluator.evaluate.return_value = EvaluationResult(
            success=True, evaluation="ok"
        )
        orchestrator = Orchestrator(
            research_agent=research,
            planner_agent=planner,
            executor_agent=executor,
            evaluator_agent=evaluator,
        )

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        ticker_task = asyncio.create_task(ticker())
        try:
            result = await orchestrator.run("goal", agent=MagicMock())
        finally:
            ticker_task.cancel()

        self.assertTrue(result.success)
        # A blocked loop would give 0 ticks during the 0.3 s research call.
        self.assertGreaterEqual(ticks, 5)


if __name__ == "__main__":
    unittest.main()

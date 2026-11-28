from api_test_support import make_client  # noqa: I001

import unittest
from unittest.mock import AsyncMock, Mock, patch

from agents.agent import AIagent
from agents.evaluator_agent import EvaluatorAgent
from api.server import app
from core.exceptions import MCPCommunicationError
from integrations.manager import MCPManager

SECRET_DETAIL = "C:\\internal\\path secret-token-123"


class TestNoInnerErrorText(unittest.IsolatedAsyncioTestCase):

    async def test_discovery_failure_message_hides_inner_error(self):
        client = Mock()
        client.connect = AsyncMock()
        client.list_tools = AsyncMock(side_effect=RuntimeError(SECRET_DETAIL))
        client.close = AsyncMock()
        manager = MCPManager(tool_registry=Mock())

        with patch("integrations.manager.MCPClient", return_value=client):
            with self.assertRaises(MCPCommunicationError) as context:
                await manager.connect_server("srv", transport=Mock())

        self.assertNotIn(SECRET_DETAIL, str(context.exception))
        self.assertIsInstance(context.exception.__cause__, RuntimeError)

    def test_evaluator_parse_error_uses_fixed_reason(self):
        with patch("agents.evaluator_agent.geminiAI", return_value="not json"):
            result = EvaluatorAgent().evaluate("g", "r", [], {})

        self.assertFalse(result.success)
        self.assertEqual(result.error.message, "the response was not valid JSON")
        self.assertNotIn("Expecting value", result.evaluation)

    def test_evaluator_format_error_keeps_its_own_message(self):
        with patch(
            "agents.evaluator_agent.geminiAI",
            return_value='{"success": "yes", "evaluation": "x"}',
        ):
            result = EvaluatorAgent().evaluate("g", "r", [], {})

        self.assertEqual(result.error.message, "'success' must be a boolean")

    def test_legacy_tool_error_is_generic(self):
        registry = Mock()
        registry.execute.side_effect = RuntimeError(SECRET_DETAIL)
        with patch.object(AIagent, "load_memory"), patch.object(
            AIagent, "save_memory"
        ), patch.object(AIagent, "reflect_on_action", return_value="r"):
            agent = AIagent(
                "a", "g", 100, "idle",
                knowledge_base=Mock(),
                memory_manager=Mock(),
                tool_registry=registry,
            )
            agent.execute_tool("work")

        self.assertEqual(
            agent.short_term_memory[0]["result"], "error: tool execution failed"
        )

    def test_api_error_response_hides_cause(self):
        error = MCPCommunicationError("MCP server unavailable.", code="mcp_down")
        error.__cause__ = RuntimeError(SECRET_DETAIL)

        with patch("api.server.research_agent.research", side_effect=error):
            response = make_client(app).post("/research", params={"query": "q"})

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["message"], "MCP server unavailable.")
        self.assertNotIn(SECRET_DETAIL, response.text)


class TestQuietLoggers(unittest.TestCase):

    def test_request_details_are_not_logged_at_info(self):
        import logging

        from core.logger import QUIET_LOGGERS, configure_logging

        configure_logging()  # log_isolation points it at a temp file

        for name in ("httpx2", "httpcore2.http11", "mcp.client.streamable_http"):
            with self.subTest(logger=name):
                self.assertTrue(any(name.startswith(q) for q in QUIET_LOGGERS))
                self.assertFalse(logging.getLogger(name).isEnabledFor(logging.INFO))
                self.assertTrue(logging.getLogger(name).isEnabledFor(logging.WARNING))


if __name__ == "__main__":
    unittest.main()

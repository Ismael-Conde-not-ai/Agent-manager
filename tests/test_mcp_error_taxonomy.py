"""Phase 3 step 4: distinct MCP error codes and safe retry flags (R4)."""

from api_test_support import make_client  # noqa: I001

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from mcp.shared.exceptions import MCPError

from core.exceptions import MCPCommunicationError
from integrations.config_loader import MCPConfigLoader
from integrations.execution_service import ToolExecutionService, is_retryable
from integrations.manager import MCPManager
from integrations.transports.http_transport import StreamableHTTPTransport
from test_mcp_connection_isolation import CHAOS_SERVER, chaos_http_server, kill, stdio_transport
from test_mcp_reconnect import start_http_on
from tools.registry import ToolRegistry

NO_RECONNECT = {"AGENT_MCP_RECONNECT_MAX_ATTEMPTS": "0"}


class TestRetryRules(unittest.TestCase):

    def test_rules(self):
        cases = {
            ("mcp_not_connected", False): True,
            ("mcp_session_expired", False): True,
            ("mcp_timeout", False): False,
            ("mcp_timeout", True): True,
            ("mcp_connection_lost", False): False,
            ("mcp_connection_lost", True): True,
            ("mcp_call_failed", True): False,
            ("mcp_tool_error", True): False,
        }
        for (code, idempotent), expected in cases.items():
            with self.subTest(code=code, idempotent=idempotent):
                self.assertIs(is_retryable(code, idempotent), expected)


class TestErrorCodes(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        env = patch.dict(os.environ, {**NO_RECONNECT, "AGENT_MCP_TIMEOUT_SECONDS": "3"})
        env.start()
        self.addCleanup(env.stop)
        self.registry = ToolRegistry()
        self.manager = MCPManager(tool_registry=self.registry)
        self.service = ToolExecutionService(self.registry, self.manager)

    async def asyncTearDown(self):
        await self.manager.close_all()

    async def failure(self, tool, **arguments):
        with self.assertRaises(MCPCommunicationError) as context:
            await asyncio.wait_for(
                self.service.execute(tool, arguments=arguments), timeout=30
            )
        return context.exception

    async def connect(self, name="chaos", idempotent=()):
        await self.manager.connect_server(
            name, transport=stdio_transport(), idempotent_tools=list(idempotent)
        )

    async def test_timeout_is_not_retryable_by_default(self):
        await self.connect()

        error = await self.failure("chaos.slow", seconds=10)

        self.assertEqual(error.code, "mcp_timeout")
        self.assertFalse(error.retryable)
        self.assertEqual(error.details["tool_name"], "chaos.slow")

    async def test_timeout_of_idempotent_tool_is_retryable(self):
        await self.connect(idempotent=["slow"])

        error = await self.failure("chaos.slow", seconds=10)

        self.assertEqual(error.code, "mcp_timeout")
        self.assertTrue(error.retryable)
        self.assertTrue(error.details["idempotent"])

    async def test_connection_lost_mid_call_is_not_retryable(self):
        await self.connect()

        error = await self.failure("chaos.crash")

        self.assertEqual(error.code, "mcp_connection_lost")
        self.assertFalse(error.retryable)

    async def test_down_server_error_is_retryable(self):
        await self.connect()
        await self.failure("chaos.crash")

        error = await self.failure("chaos.echo", text="x")

        self.assertEqual(error.code, "mcp_not_connected")
        self.assertTrue(error.retryable)

    async def test_expired_session_is_retryable(self):
        with chaos_http_server() as (url, process):
            port = int(url.split(":")[2].split("/")[0])
            await self.manager.connect_server(
                "restarty", transport=StreamableHTTPTransport(url)
            )
            kill(process)
            restarted = start_http_on(port)
            try:
                error = await self.failure("restarty.echo", text="x")
            finally:
                kill(restarted)

        self.assertEqual(error.code, "mcp_session_expired")
        self.assertTrue(error.retryable)

    async def test_tool_error_result_is_not_retryable(self):
        await self.connect()

        result = await self.service.execute("chaos.fail", arguments={})

        self.assertFalse(result["success"])
        self.assertEqual(result["error"]["code"], "mcp_tool_error")
        self.assertFalse(result["error"]["retryable"])

    async def test_other_server_errors_are_not_retryable(self):
        registry = ToolRegistry()
        registry.register_mcp("srv.tool", "srv", "tool", idempotent=True)
        manager = Mock()
        manager.call_tool = AsyncMock(side_effect=MCPError(-32602, "Invalid params"))
        service = ToolExecutionService(registry, manager)

        with self.assertRaises(MCPCommunicationError) as context:
            await service.execute("srv.tool", arguments={})

        self.assertEqual(context.exception.code, "mcp_call_failed")
        self.assertFalse(context.exception.retryable)


class TestIdempotentConfig(unittest.TestCase):

    def test_config_validates_idempotent_tools(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "mcp.json"
            path.write_text(json.dumps({"servers": [
                {"name": "a", "command": "python", "idempotent_tools": "echo"},
            ]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "idempotent_tools"):
                MCPConfigLoader(path).load()

    def test_api_lists_idempotent_flag(self):
        from api.server import app

        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "mcp.json"
            config.write_text(json.dumps({"servers": [
                {"name": "chaos", "command": sys.executable, "args": [CHAOS_SERVER],
                 "allowed_tools": ["echo", "slow"], "idempotent_tools": ["echo"]},
            ]}), encoding="utf-8")
            with patch.dict(os.environ, {"AGENT_MCP_CONFIG": str(config)}):
                with make_client(app) as client:
                    tools = {t["name"]: t for t in client.get("/mcp/tools").json()["tools"]}

        self.assertTrue(tools["chaos.echo"]["idempotent"])
        self.assertFalse(tools["chaos.slow"]["idempotent"])


if __name__ == "__main__":
    unittest.main()

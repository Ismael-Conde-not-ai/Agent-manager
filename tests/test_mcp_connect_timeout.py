"""Phase 3 step 5: starting a server has its own timeout (R5)."""

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.exceptions import MCPCommunicationError
from core.limits import mcp_connect_timeout_seconds
from integrations.client import MCPClient, wait_for_background_cleanups
from integrations.config_loader import MCPConfigLoader
from integrations.execution_service import ToolExecutionService
from integrations.manager import MCPManager
from integrations.transports.stdio_transport import StdioTransport
from test_mcp_connection_isolation import CHAOS_SERVER
from tools.registry import ToolRegistry


def slow_start(seconds):
    return StdioTransport(
        command=sys.executable,
        args=[CHAOS_SERVER, "--startup-delay", str(seconds)],
    )


class HangingTransport:
    """A transport that never gets as far as the MCP handshake."""

    @contextlib.asynccontextmanager
    async def open(self):
        await asyncio.Event().wait()
        yield None, None


class TestConnectTimeout(unittest.IsolatedAsyncioTestCase):

    async def asyncTearDown(self):
        # Failed connects finish cleaning up in the background.
        await wait_for_background_cleanups(timeout=30)

    def test_default_is_60_seconds(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mcp_connect_timeout_seconds(), 60)

    async def test_slow_server_connects_although_call_timeout_is_short(self):
        registry = ToolRegistry()
        manager = MCPManager(tool_registry=registry)
        service = ToolExecutionService(registry, manager)
        env = {"AGENT_MCP_TIMEOUT_SECONDS": "1", "AGENT_MCP_CONNECT_TIMEOUT_SECONDS": "20"}
        try:
            with patch.dict(os.environ, env):
                await manager.connect_server("slow", transport=slow_start(3))
                result = await service.execute("slow.echo", arguments={"text": "up"})
                with self.assertRaises(MCPCommunicationError) as context:
                    await service.execute("slow.slow", arguments={"seconds": 5})
        finally:
            await manager.close_all()

        self.assertEqual(result["result"], "up")
        self.assertEqual(context.exception.code, "mcp_timeout")

    async def test_server_slower_than_connect_timeout_fails_clearly(self):
        client = MCPClient("slow")
        start = time.perf_counter()

        with self.assertRaises(MCPCommunicationError) as context:
            await client.connect(transport=slow_start(10), connect_timeout=1)

        self.assertEqual(context.exception.code, "mcp_connect_timeout")
        self.assertLess(time.perf_counter() - start, 6)
        self.assertFalse(client.is_connected)

    async def test_transport_that_never_starts_hits_the_deadline(self):
        client = MCPClient("hanging")
        start = time.perf_counter()

        with self.assertRaises(MCPCommunicationError) as context:
            await client.connect(transport=HangingTransport(), connect_timeout=0.5)

        self.assertEqual(context.exception.code, "mcp_connect_timeout")
        self.assertLess(time.perf_counter() - start, 5)
        self.assertFalse(client.is_connected)

    async def test_per_server_timeout_is_used_for_reconnects(self):
        manager = MCPManager(tool_registry=ToolRegistry())
        try:
            await manager.connect_server(
                "slow", transport=slow_start(0), connect_timeout=25
            )
            self.assertEqual(manager._connect_timeouts["slow"], 25)
        finally:
            await manager.close_all()


class TestConnectTimeoutConfig(unittest.TestCase):

    def load(self, value):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "mcp.json"
            path.write_text(json.dumps({"servers": [
                {"name": "a", "command": "python", "connect_timeout_seconds": value},
            ]}), encoding="utf-8")
            return MCPConfigLoader(path).load()

    def test_valid_value(self):
        self.assertEqual(self.load(90)["servers"][0]["connect_timeout_seconds"], 90)

    def test_invalid_values(self):
        for value in (0, -1, "60", True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "connect_timeout_seconds"):
                    self.load(value)


if __name__ == "__main__":
    unittest.main()

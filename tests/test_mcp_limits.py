"""Phase 3 step 6: per-server limits on concurrent calls and result size (R7)."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from core.exceptions import MCPCommunicationError
from core.limits import mcp_max_concurrent_calls, mcp_max_result_bytes
from integrations.config_loader import MCPConfigLoader
from integrations.execution_service import ToolExecutionService
from integrations.manager import MCPManager
from test_mcp_connection_isolation import stdio_transport
from tools.registry import ToolRegistry


class TestDefaults(unittest.TestCase):

    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mcp_max_concurrent_calls(), 10)
            self.assertEqual(mcp_max_result_bytes(), 5 * 1024 * 1024)


class TestPerServerLimits(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.registry = ToolRegistry()
        self.manager = MCPManager(tool_registry=self.registry)
        self.service = ToolExecutionService(self.registry, self.manager)

    async def asyncTearDown(self):
        await self.manager.close_all()

    def call(self, tool, **arguments):
        return self.service.execute(tool, arguments=arguments)

    async def test_calls_beyond_the_limit_wait_their_turn(self):
        await self.manager.connect_server(
            "chaos", transport=stdio_transport(), max_concurrent_calls=2
        )
        start = time.perf_counter()

        results = await asyncio.gather(*(self.call("chaos.slow", seconds=1) for _ in range(4)))

        elapsed = time.perf_counter() - start
        self.assertTrue(all(r["success"] for r in results))
        # Two at a time: about 2 s, not about 1 s (unlimited) or 4 s (serial).
        self.assertGreaterEqual(elapsed, 1.9)
        self.assertLess(elapsed, 3.5)

    async def test_no_free_slot_within_timeout_fails_as_busy(self):
        await self.manager.connect_server(
            "chaos", transport=stdio_transport(), max_concurrent_calls=1
        )
        blocker = asyncio.create_task(self.call("chaos.slow", seconds=3))
        await asyncio.sleep(0.3)

        with patch.dict(os.environ, {"AGENT_MCP_TIMEOUT_SECONDS": "0.5"}):
            with self.assertRaises(MCPCommunicationError) as context:
                await self.call("chaos.echo", text="x")
        await blocker

        self.assertEqual(context.exception.code, "mcp_busy")
        self.assertTrue(context.exception.retryable)
        self.assertEqual(
            self.manager.server_status()[0]["status"], "connected"
        )

    async def test_default_limit_still_lets_many_calls_through(self):
        await self.manager.connect_server("chaos", transport=stdio_transport())

        results = await asyncio.gather(*(self.call("chaos.echo", text=str(i)) for i in range(30)))

        self.assertEqual(len(results), 30)
        self.assertTrue(all(r["success"] for r in results))

    async def test_result_over_the_limit_is_rejected(self):
        await self.manager.connect_server(
            "chaos", transport=stdio_transport(), max_result_bytes=100_000
        )

        with self.assertRaises(MCPCommunicationError) as context:
            await self.call("chaos.big", megabytes=1)
        small = await self.call("chaos.echo", text="fits")

        self.assertEqual(context.exception.code, "mcp_result_too_large")
        self.assertFalse(context.exception.retryable)
        self.assertGreater(context.exception.details["size"], 100_000)
        self.assertEqual(small["result"], "fits")

    async def test_default_result_limit_applies_without_manager_support(self):
        registry = ToolRegistry()
        registry.register_mcp("srv.tool", "srv", "tool")
        manager = Mock(spec=["call_tool"])
        manager.call_tool = AsyncMock(return_value=Mock(
            is_error=False, structuredContent=None,
            content=[Mock(text="x" * 200)],
        ))
        service = ToolExecutionService(registry, manager)

        with patch.dict(os.environ, {"AGENT_MCP_MAX_RESULT_BYTES": "100"}):
            with self.assertRaises(MCPCommunicationError) as context:
                await service.execute("srv.tool", arguments={})

        self.assertEqual(context.exception.code, "mcp_result_too_large")


class TestLimitConfig(unittest.TestCase):

    def load(self, **limits):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "mcp.json"
            path.write_text(json.dumps({"servers": [
                {"name": "a", "command": "python", **limits},
            ]}), encoding="utf-8")
            return MCPConfigLoader(path).load()

    def test_valid_limits(self):
        server = self.load(max_concurrent_calls=4, max_result_bytes=1000)["servers"][0]
        self.assertEqual((server["max_concurrent_calls"], server["max_result_bytes"]), (4, 1000))

    def test_invalid_limits(self):
        for name in ("max_concurrent_calls", "max_result_bytes"):
            for value in (0, -1, 1.5, "4", True):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, name):
                        self.load(**{name: value})


if __name__ == "__main__":
    unittest.main()

"""Phase 3 step 2: detect lost servers, fail fast and report status (R3)."""

from api_test_support import make_client  # noqa: I001

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.exceptions import MCPCommunicationError
from integrations.execution_service import ToolExecutionService
from integrations.manager import MCPManager
from integrations.transports.http_transport import StreamableHTTPTransport
from test_mcp_connection_isolation import (
    CHAOS_SERVER,
    chaos_http_server,
    kill,
    stdio_transport,
)
from tools.registry import ToolRegistry


def wait_for_port(port, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


NO_RECONNECT = {"AGENT_MCP_RECONNECT_MAX_ATTEMPTS": "0"}


class TestServerStatus(unittest.IsolatedAsyncioTestCase):
    """Detection only: reconnecting is disabled here (see test_mcp_reconnect)."""

    async def asyncSetUp(self):
        env = patch.dict(os.environ, NO_RECONNECT)
        env.start()
        self.addCleanup(env.stop)
        self.registry = ToolRegistry()
        self.manager = MCPManager(tool_registry=self.registry)
        self.service = ToolExecutionService(self.registry, self.manager)

    async def asyncTearDown(self):
        await self.manager.close_all()

    async def call(self, tool, **arguments):
        return await asyncio.wait_for(
            self.service.execute(tool, arguments=arguments), timeout=30
        )

    def status(self, name):
        return {s["name"]: s for s in self.manager.server_status()}[name]

    async def test_crashed_stdio_server_is_marked_down_and_fails_fast(self):
        await self.manager.connect_server("crashy", transport=stdio_transport())
        self.assertEqual(self.status("crashy")["status"], "connected")

        with self.assertRaises(MCPCommunicationError) as context:
            await self.call("crashy.crash")
        self.assertEqual(context.exception.code, "mcp_connection_lost")
        self.assertEqual(self.status("crashy"), {
            "name": "crashy", "status": "down", "error": "mcp_connection_lost",
        })

        start = time.perf_counter()
        with self.assertRaises(MCPCommunicationError) as context:
            await self.call("crashy.echo", text="x")
        self.assertEqual(context.exception.code, "mcp_not_connected")
        self.assertEqual(context.exception.details["reason"], "mcp_connection_lost")
        self.assertLess(time.perf_counter() - start, 0.5)

    async def test_killed_http_server_is_marked_down(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "flaky", transport=StreamableHTTPTransport(url)
            )
            kill(process)
            with contextlib.suppress(MCPCommunicationError):
                await self.call("flaky.echo", text="x")

            self.assertEqual(self.status("flaky")["status"], "down")
            with self.assertRaises(MCPCommunicationError) as context:
                await self.call("flaky.echo", text="x")
            self.assertEqual(context.exception.code, "mcp_not_connected")

    async def test_restarted_http_server_reports_expired_session(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "restarty", transport=StreamableHTTPTransport(url)
            )
            port = url.split(":")[2].split("/")[0]
            kill(process)
            restarted = subprocess.Popen(
                [sys.executable, CHAOS_SERVER, "--http-port", port],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                wait_for_port(int(port))
                with self.assertRaises(MCPCommunicationError) as context:
                    await self.call("restarty.echo", text="x")
                self.assertEqual(context.exception.code, "mcp_session_expired")
                self.assertEqual(
                    self.status("restarty"),
                    {"name": "restarty", "status": "down", "error": "mcp_session_expired"},
                )
            finally:
                restarted.kill()
                restarted.wait()

    async def test_timeout_and_tool_errors_keep_server_up(self):
        await self.manager.connect_server("steady", transport=stdio_transport())

        with patch.dict(os.environ, {"AGENT_MCP_TIMEOUT_SECONDS": "1"}):
            with self.assertRaises(MCPCommunicationError):
                await self.call("steady.slow", seconds=5)
        result = await self.call("steady.fail")

        self.assertFalse(result["success"])
        self.assertEqual(self.status("steady")["status"], "connected")
        self.assertEqual((await self.call("steady.echo", text="ok"))["result"], "ok")

    async def test_close_leaves_server_disconnected_not_down(self):
        await self.manager.connect_server("crashy", transport=stdio_transport())
        client = self.manager.clients["crashy"]
        with contextlib.suppress(MCPCommunicationError):
            await self.call("crashy.crash")
        self.assertEqual(client.status, "down")

        await client.close()

        self.assertEqual(client.status, "disconnected")


class TestApiReportsServerStatus(unittest.TestCase):

    def test_down_server_shows_in_servers_tools_and_health(self):
        from api.server import app

        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "mcp.json"
            config.write_text(json.dumps({"servers": [
                {"name": "healthy", "command": sys.executable,
                 "args": [CHAOS_SERVER], "allowed_tools": ["echo"]},
                {"name": "crashy", "command": sys.executable,
                 "args": [CHAOS_SERVER], "allowed_tools": ["echo", "crash"]},
            ]}), encoding="utf-8")

            with patch.dict(os.environ, {"AGENT_MCP_CONFIG": str(config), **NO_RECONNECT}):
                with make_client(app) as client:
                    before = client.get("/system/health").json()
                    crash = client.post("/mcp/tools/crashy.crash", json={})
                    after_call = client.post("/mcp/tools/crashy.echo", json={"text": "x"})
                    health = client.get("/system/health").json()
                    servers = client.get("/mcp/servers").json()
                    tools = {t["name"]: t for t in client.get("/mcp/tools").json()["tools"]}

        self.assertEqual(before["status"], "running")
        self.assertEqual(crash.status_code, 502)
        self.assertEqual(after_call.status_code, 502)
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(health["mcp"], {"connected": 1, "down": ["crashy"]})
        self.assertEqual(servers["connected_servers"], ["healthy"])
        self.assertEqual(
            {s["name"]: s["status"] for s in servers["servers"]},
            {"healthy": "connected", "crashy": "down"},
        )
        self.assertTrue(tools["healthy.echo"]["available"])
        self.assertFalse(tools["crashy.echo"]["available"])


if __name__ == "__main__":
    unittest.main()

"""Phase 3 step 3: lost MCP servers are reconnected in the background (R3)."""

from api_test_support import make_client  # noqa: I001

import asyncio
import contextlib
import json
import os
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
from test_mcp_server_status import wait_for_port
from tools.registry import ToolRegistry

FAST_RECONNECT = {
    "AGENT_MCP_RECONNECT_INITIAL_DELAY_SECONDS": "0.1",
    "AGENT_MCP_RECONNECT_MAX_DELAY_SECONDS": "0.5",
    "AGENT_MCP_RECONNECT_MAX_ATTEMPTS": "40",
}


def start_http_on(port):
    process = subprocess.Popen(
        [sys.executable, CHAOS_SERVER, "--http-port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    wait_for_port(port)
    return process


class TestReconnect(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        env = patch.dict(os.environ, FAST_RECONNECT)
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
        return {s["name"]: s for s in self.manager.server_status()}[name]["status"]

    async def wait_for_status(self, name, expected, timeout=30):
        deadline = time.monotonic() + timeout
        while self.status(name) != expected:
            if time.monotonic() > deadline:
                self.fail(f"{name} stayed {self.status(name)}, expected {expected}")
            await asyncio.sleep(0.05)

    async def test_crashed_stdio_server_comes_back_with_a_new_process(self):
        await self.manager.connect_server("crashy", transport=stdio_transport())
        pid_before = (await self.call("crashy.pid"))["result"]

        with contextlib.suppress(MCPCommunicationError):
            await self.call("crashy.crash")
        self.assertIn(self.status("crashy"), {"reconnecting", "down"})

        await self.wait_for_status("crashy", "connected")
        pid_after = (await self.call("crashy.pid"))["result"]

        self.assertNotEqual(pid_before, pid_after)
        self.assertIn("crashy.echo", self.registry.list_tools())

    async def test_http_server_back_after_downtime_is_reconnected(self):
        with chaos_http_server() as (url, process):
            port = int(url.split(":")[2].split("/")[0])
            await self.manager.connect_server(
                "flaky", transport=StreamableHTTPTransport(url)
            )
            kill(process)
            with contextlib.suppress(MCPCommunicationError):
                await self.call("flaky.echo", text="x")
            await asyncio.sleep(1)  # a few attempts fail while it is down
            self.assertEqual(self.status("flaky"), "reconnecting")

            restarted = start_http_on(port)
            try:
                await self.wait_for_status("flaky", "connected")
                result = await self.call("flaky.echo", text="back")
                self.assertEqual(result["result"], "back")
            finally:
                kill(restarted)

    async def test_expired_session_is_renewed(self):
        with chaos_http_server() as (url, process):
            port = int(url.split(":")[2].split("/")[0])
            await self.manager.connect_server(
                "restarty", transport=StreamableHTTPTransport(url)
            )
            kill(process)
            restarted = start_http_on(port)
            try:
                with self.assertRaises(MCPCommunicationError) as context:
                    await self.call("restarty.echo", text="x")
                self.assertEqual(context.exception.code, "mcp_session_expired")

                await self.wait_for_status("restarty", "connected")
                result = await self.call("restarty.echo", text="new session")
                self.assertEqual(result["result"], "new session")
            finally:
                kill(restarted)

    async def test_gives_up_after_max_attempts(self):
        with patch.dict(os.environ, {"AGENT_MCP_RECONNECT_MAX_ATTEMPTS": "2"}):
            with chaos_http_server() as (url, process):
                await self.manager.connect_server(
                    "gone", transport=StreamableHTTPTransport(url)
                )
                kill(process)
                with contextlib.suppress(MCPCommunicationError):
                    await self.call("gone.echo", text="x")

                await self.wait_for_status("gone", "down")

        self.assertFalse(self.manager.is_reconnecting("gone"))
        self.assertEqual(
            self.manager.server_status()[0]["error"], "mcp_connection_failed"
        )

    async def test_close_all_stops_reconnecting(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "gone", transport=StreamableHTTPTransport(url)
            )
            kill(process)
            with contextlib.suppress(MCPCommunicationError):
                await self.call("gone.echo", text="x")
            self.assertTrue(self.manager.is_reconnecting("gone"))

            start = time.perf_counter()
            await asyncio.wait_for(self.manager.close_all(), timeout=15)

        self.assertLess(time.perf_counter() - start, 5)
        self.assertEqual(self.manager.server_status(), [])
        self.assertFalse(
            [t for t in asyncio.all_tasks() if t.get_name().startswith("mcp-reconnect")]
        )

    async def test_reconnect_can_be_disabled(self):
        with patch.dict(os.environ, {"AGENT_MCP_RECONNECT_MAX_ATTEMPTS": "0"}):
            await self.manager.connect_server("crashy", transport=stdio_transport())
            with contextlib.suppress(MCPCommunicationError):
                await self.call("crashy.crash")
            await asyncio.sleep(0.5)

        self.assertEqual(self.status("crashy"), "down")
        self.assertFalse(self.manager.is_reconnecting("crashy"))


class TestApiRecovers(unittest.TestCase):

    def test_health_goes_degraded_then_back_to_running(self):
        from api.server import app

        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "mcp.json"
            config.write_text(json.dumps({"servers": [
                {"name": "crashy", "command": sys.executable,
                 "args": [CHAOS_SERVER], "allowed_tools": ["echo", "crash"]},
            ]}), encoding="utf-8")

            with patch.dict(os.environ, {"AGENT_MCP_CONFIG": str(config), **FAST_RECONNECT}):
                with make_client(app) as client:
                    client.post("/mcp/tools/crashy.crash", json={})
                    degraded = client.get("/system/health").json()

                    deadline = time.monotonic() + 30
                    health = degraded
                    while health["status"] != "running" and time.monotonic() < deadline:
                        time.sleep(0.1)
                        health = client.get("/system/health").json()
                    echo = client.post("/mcp/tools/crashy.echo", json={"text": "ok"})

        self.assertEqual(degraded["status"], "degraded")
        self.assertEqual(health["status"], "running")
        self.assertEqual(echo.status_code, 200)
        self.assertEqual(echo.json()["result"], "ok")


if __name__ == "__main__":
    unittest.main()

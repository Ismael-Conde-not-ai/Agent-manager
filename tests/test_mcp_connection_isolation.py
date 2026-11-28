"""Phase 3 step 1: one MCP connection failing must not affect anything else.

These tests reproduce the diagnosis findings R1, R2 and R6 with a real
chaos MCP server (tests/mcp_chaos_server.py) over stdio and HTTP.
"""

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
from integrations.client import MCPClient
from integrations.execution_service import ToolExecutionService
from integrations.manager import MCPManager
from integrations.transports.http_transport import StreamableHTTPTransport
from integrations.transports.stdio_transport import StdioTransport
from tools.registry import ToolRegistry

CHAOS_SERVER = str(Path(__file__).with_name("mcp_chaos_server.py"))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def chaos_http_server():
    """Start the chaos server over HTTP; yields (url, process)."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, CHAOS_SERVER, "--http-port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("chaos HTTP server did not start") from None
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/mcp", process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def kill(process):
    process.kill()
    process.wait()


def stdio_transport():
    return StdioTransport(command=sys.executable, args=[CHAOS_SERVER])


class TestConnectionIsolation(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.registry = ToolRegistry()
        self.manager = MCPManager(tool_registry=self.registry)
        self.service = ToolExecutionService(self.registry, self.manager)

    async def asyncTearDown(self):
        await self.manager.close_all()

    async def call(self, tool, **arguments):
        return await asyncio.wait_for(
            self.service.execute(tool, arguments=arguments), timeout=30
        )

    async def test_dead_http_server_does_not_cancel_caller_or_other_servers(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "healthy", transport=stdio_transport()
            )
            await self.manager.connect_server(
                "flaky", transport=StreamableHTTPTransport(url)
            )
            kill(process)

            with self.assertRaises(MCPCommunicationError):
                await self.call("flaky.echo", text="x")

            # The caller was not cancelled, and the other server still works.
            self.assertEqual(asyncio.current_task().cancelling(), 0)
            result = await self.call("healthy.echo", text="still here")
            self.assertEqual(result["result"], "still here")

    async def test_later_calls_to_a_lost_http_server_fail_as_errors(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "flaky", transport=StreamableHTTPTransport(url)
            )
            kill(process)

            for _ in range(2):
                with self.assertRaises(MCPCommunicationError):
                    await self.call("flaky.echo", text="x")

    async def test_connection_opened_in_one_task_serves_calls_from_others(self):
        # Like the API: the lifespan task connects, request tasks call.
        connect_task = asyncio.create_task(
            self.manager.connect_server("healthy", transport=stdio_transport())
        )
        await connect_task

        results = await asyncio.gather(*(
            asyncio.create_task(self.call("healthy.echo", text=str(i)))
            for i in range(5)
        ))

        self.assertEqual([r["result"] for r in results], ["0", "1", "2", "3", "4"])

    async def test_close_after_server_died_does_not_raise(self):
        with chaos_http_server() as (url, process):
            await self.manager.connect_server(
                "flaky", transport=StreamableHTTPTransport(url)
            )
            await self.manager.connect_server(
                "crashy", transport=stdio_transport()
            )
            kill(process)
            with contextlib.suppress(MCPCommunicationError):
                await self.call("flaky.echo", text="x")
            with contextlib.suppress(MCPCommunicationError):
                await self.call("crashy.crash")

            await asyncio.wait_for(self.manager.close_all(), timeout=30)

        self.assertEqual(await self.manager.list_servers(), [])

    async def test_unreachable_server_reports_connection_failure(self):
        client = MCPClient("down")
        with self.assertRaises(MCPCommunicationError) as context:
            await client.connect(
                transport=StreamableHTTPTransport(
                    f"http://127.0.0.1:{free_port()}/mcp"
                )
            )

        self.assertEqual(context.exception.code, "mcp_connection_failed")
        self.assertFalse(client.is_connected)


class TestApiSurvivesDeadServer(unittest.TestCase):
    """R1 through the real app: lifespan, routes and shutdown."""

    def test_healthy_server_keeps_working_and_shutdown_is_clean(self):
        from api.server import app

        with tempfile.TemporaryDirectory() as temp_dir, chaos_http_server() as (
            url,
            process,
        ):
            config = Path(temp_dir) / "mcp.json"
            config.write_text(json.dumps({"servers": [
                {"name": "healthy", "command": sys.executable,
                 "args": [CHAOS_SERVER], "allowed_tools": ["echo"]},
                {"name": "flaky", "transport": {"type": "streamable-http", "url": url},
                 "allowed_tools": ["echo"]},
            ]}), encoding="utf-8")

            with patch.dict(os.environ, {"AGENT_MCP_CONFIG": str(config)}):
                with make_client(app) as client:
                    kill(process)

                    dead = client.post("/mcp/tools/flaky.echo", json={"text": "x"})
                    healthy = client.post(
                        "/mcp/tools/healthy.echo", json={"text": "ok"}
                    )
                    servers = client.get("/mcp/servers").json()

        self.assertEqual(dead.status_code, 502)
        self.assertEqual(healthy.status_code, 200)
        self.assertEqual(healthy.json()["result"], "ok")
        self.assertIn("healthy", servers["connected_servers"])


if __name__ == "__main__":
    unittest.main()

import asyncio
import contextlib
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from core.exceptions import MCPCommunicationError, ValidationError
from integrations.client import MCPClient
from integrations.config_loader import MCPConfigLoader
from integrations.manager import MAX_SCHEMA_DEPTH, MCPManager
from tools.registry import ToolRegistry

TOOLS = [
    {"name": "add_numbers", "description": "Add.", "input_schema": {"type": "object"}},
    {"name": "delete_files", "description": "Danger.", "input_schema": {"type": "object"}},
]


def fake_client_factory(tools=TOOLS, fail=False):
    def create(server_name):
        client = Mock()
        client.server_name = server_name
        client.connect = AsyncMock(
            side_effect=RuntimeError("down") if fail else None
        )
        client.list_tools = AsyncMock(return_value=tools)
        client.close = AsyncMock()
        return client

    return create


class TestConfigValidation(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "mcp.json"

    def load(self, server):
        self.path.write_text(json.dumps({"servers": [server]}), encoding="utf-8")
        return MCPConfigLoader(self.path).load()

    def test_server_name_with_dot_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "may only contain"):
            self.load({"name": "a.b", "command": "python"})

    def test_required_must_be_boolean(self):
        with self.assertRaisesRegex(ValueError, "required"):
            self.load({"name": "a", "command": "python", "required": "yes"})

    def test_allowed_tools_must_be_names(self):
        with self.assertRaisesRegex(ValueError, "allowed_tools"):
            self.load({"name": "a", "command": "python", "allowed_tools": "*"})

    def test_plain_http_only_for_local_hosts(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            self.load({
                "name": "remote",
                "transport": {"type": "streamable-http", "url": "http://example.com/mcp"},
            })

        config = self.load({
            "name": "remote",
            "transport": {"type": "streamable-http", "url": "https://example.com/mcp"},
        })
        self.assertEqual(config["servers"][0]["name"], "remote")

    def test_config_path_from_environment(self):
        self.path.write_text(json.dumps({"servers": []}), encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_MCP_CONFIG": str(self.path)}):
            self.assertEqual(MCPConfigLoader().config_path, self.path)

    def test_default_config_has_no_test_servers(self):
        with patch.dict(os.environ, {"AGENT_MCP_CONFIG": ""}):
            self.assertEqual(MCPConfigLoader().load_enabled_servers(), [])


class TestToolPolicy(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.registry = ToolRegistry()
        self.manager = MCPManager(tool_registry=self.registry)

    async def connect_configured(self, server, fail=False):
        loader = Mock()
        loader.load_enabled_servers.return_value = [server]
        with patch(
            "integrations.manager.MCPClient",
            side_effect=fake_client_factory(fail=fail),
        ), patch(
            "integrations.manager.MCPTransportFactory.create",
            return_value=Mock(),
        ):
            return await self.manager.connect_configured_servers(loader)

    async def test_configured_server_without_allowlist_exposes_nothing(self):
        await self.connect_configured({"name": "srv"})

        self.assertEqual(await self.manager.list_servers(), ["srv"])
        self.assertEqual(self.registry.list_tools(), [])

    async def test_only_allowed_tools_are_registered(self):
        await self.connect_configured(
            {"name": "srv", "allowed_tools": ["add_numbers"]}
        )

        self.assertEqual(self.registry.list_tools(), ["srv.add_numbers"])

    async def test_wildcard_allows_all_tools(self):
        await self.connect_configured({"name": "srv", "allowed_tools": ["*"]})

        self.assertEqual(
            sorted(self.registry.list_tools()),
            ["srv.add_numbers", "srv.delete_files"],
        )

    async def test_optional_server_failure_does_not_stop_startup(self):
        results = await self.connect_configured(
            {"name": "srv", "required": False}, fail=True
        )

        self.assertEqual(results, {})
        self.assertEqual(await self.manager.list_servers(), [])

    async def test_required_server_failure_still_raises(self):
        with self.assertRaises(Exception):
            await self.connect_configured({"name": "srv"}, fail=True)

    async def test_direct_connect_rejects_invalid_server_name(self):
        with self.assertRaises(ValidationError):
            await self.manager.connect_server("bad.name", transport=Mock())

    async def test_invalid_duplicate_and_oversized_tools_are_skipped(self):
        deep = {"type": "object"}
        for _ in range(MAX_SCHEMA_DEPTH + 2):
            deep = {"properties": {"x": deep}}
        tools = [
            {"name": "ok", "input_schema": {}},
            {"name": "ok", "input_schema": {}},
            {"name": "bad name!", "input_schema": {}},
            {"name": "deep", "input_schema": deep},
            {"name": "huge", "input_schema": {"description": "x" * 40_000}},
        ]
        with patch(
            "integrations.manager.MCPClient",
            side_effect=fake_client_factory(tools=tools),
        ):
            await self.manager.connect_server("srv", transport=Mock())

        self.assertEqual(self.registry.list_tools(), ["srv.ok"])


def unused_local_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/mcp"


class TestUnreachableServer(unittest.IsolatedAsyncioTestCase):
    """The MCP SDK reports an unreachable HTTP server as a cancellation."""

    def server(self, required):
        return {
            "name": "http_down",
            "transport": {"type": "streamable-http", "url": unused_local_url()},
            "required": required,
            "allowed_tools": ["*"],
        }

    async def connect(self, server):
        loader = Mock()
        loader.load_enabled_servers.return_value = [server]
        manager = MCPManager(tool_registry=ToolRegistry())
        return manager, await asyncio.wait_for(
            manager.connect_configured_servers(loader), timeout=30
        )

    async def test_optional_unreachable_server_is_skipped(self):
        manager, results = await self.connect(self.server(required=False))

        self.assertEqual(results, {})
        self.assertEqual(await manager.list_servers(), [])

    async def test_required_unreachable_server_raises_communication_error(self):
        with self.assertRaises(MCPCommunicationError) as context:
            await self.connect(self.server(required=True))

        self.assertEqual(context.exception.code, "mcp_connection_failed")

    async def test_external_cancellation_still_propagates(self):
        class HangingTransport:
            @contextlib.asynccontextmanager
            async def open(self):
                await asyncio.Event().wait()
                yield None, None

        client = MCPClient("hanging")
        task = asyncio.create_task(client.connect(transport=HangingTransport()))
        await asyncio.sleep(0.05)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(client._connected)


class TestRegistryDuplicates(unittest.TestCase):

    def test_register_mcp_refuses_duplicate_name(self):
        registry = ToolRegistry()
        registry.register_mcp("srv.tool", "srv", "tool")

        with self.assertRaises(ValueError):
            registry.register_mcp("srv.tool", "srv", "tool")


if __name__ == "__main__":
    unittest.main()


import asyncio
import json
import re
from typing import Any  # noqa: F401

from integrations.client import MCPClient, wait_for_background_cleanups
from integrations.config_loader import SERVER_NAME_PATTERN
from integrations.transport_factory import MCPTransportFactory
from core.exceptions import (
    MCPCommunicationError,
    ValidationError,
)
from core.limits import (
    mcp_max_result_bytes,
    mcp_reconnect_initial_delay,
    mcp_reconnect_max_attempts,
    mcp_reconnect_max_delay,
)
from core.logger import logger

ALLOW_ALL_TOOLS = "*"
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.\-/]{1,128}$")
MAX_SCHEMA_BYTES = 32_768
MAX_SCHEMA_DEPTH = 20


def _schema_depth(value, depth=0):
    if depth > MAX_SCHEMA_DEPTH:
        return depth
    if isinstance(value, dict):
        return max(
            (_schema_depth(item, depth + 1) for item in value.values()),
            default=depth,
        )
    if isinstance(value, list):
        return max(
            (_schema_depth(item, depth + 1) for item in value),
            default=depth,
        )
    return depth


class MCPManager:
    def __init__(self, tool_registry=None):
        self.clients: dict[str, MCPClient] = {}
        self.tool_registry = tool_registry
        self._allowed_tools: dict[str, list | None] = {}
        self._idempotent_tools: dict[str, set[str]] = {}
        self._connect_timeouts: dict[str, float | None] = {}
        self._max_result_bytes: dict[str, int | None] = {}
        self._reconnect_tasks: dict[str, asyncio.Task] = {}

    async def connect_server(
        self,
        server_name,
        command=None,
        args=None,
        env=None,
        cwd=None,
        transport=None,
        allowed_tools=None,
        idempotent_tools=None,
        connect_timeout=None,
        max_concurrent_calls=None,
        max_result_bytes=None,
    ):
        """Connect a server and register its tools.

        allowed_tools: None registers every tool (trusted code path);
        a list registers only the named tools, and ["*"] registers all.
        idempotent_tools: tools that are safe to call twice, so a timed-out
        or interrupted call may be retried.
        connect_timeout: seconds to start and initialise the server; None
        uses AGENT_MCP_CONNECT_TIMEOUT_SECONDS. Kept for reconnects.
        max_concurrent_calls, max_result_bytes: per-server limits; None uses
        AGENT_MCP_MAX_CONCURRENT_CALLS and AGENT_MCP_MAX_RESULT_BYTES.
        """
        if not isinstance(server_name, str) or not SERVER_NAME_PATTERN.fullmatch(
            server_name
        ):
            raise ValidationError(
                f"Invalid MCP server name: {server_name!r}",
                code="invalid_server_name",
            )

        if server_name in self.clients:
            raise ValidationError(
                f"Server '{server_name}' is already connected"
            )

        client = MCPClient(server_name)
        client.max_concurrent_calls = max_concurrent_calls

        if transport is not None:
            await client.connect(
                transport=transport, connect_timeout=connect_timeout
            )
        else:
            await client.connect(
                command=command,
                args=args,
                env=env,
                cwd=cwd,
                connect_timeout=connect_timeout,
            )

        self.clients[server_name] = client
        self._allowed_tools[server_name] = allowed_tools
        self._idempotent_tools[server_name] = set(idempotent_tools or [])
        self._connect_timeouts[server_name] = connect_timeout
        self._max_result_bytes[server_name] = max_result_bytes

        try:
            tools = await client.list_tools()
            self._register_tools(server_name, tools, allowed_tools)
            client.on_lost = self._on_server_lost
            return tools

        except MCPCommunicationError:
            try:
                await client.close()
            finally:
                self.clients.pop(server_name, None)
                self._unregister_tools(server_name)
            raise
        except Exception as error:
            try:
                await client.close()
            finally:
                self.clients.pop(server_name, None)
                self._unregister_tools(server_name)
            raise MCPCommunicationError(
                f"Discovery failed for MCP server '{server_name}'.",
                code="mcp_discovery_failed",
                details={"server_name": server_name},
                cause=error,
            ) from error

    
    async def connect_configured_servers(self, config_loader):
        servers = config_loader.load_enabled_servers()

        connected_servers = []
        results = {}

        try:
            for server_config in servers:
                server_name = server_config["name"]
                required = server_config.get("required", True)

                try:
                    transport = MCPTransportFactory.create(
                        server_config
                    )

                    tools = await self.connect_server(
                        server_name=server_name,
                        transport=transport,
                        # Configured servers expose no tools unless listed.
                        allowed_tools=server_config.get("allowed_tools", []),
                        idempotent_tools=server_config.get("idempotent_tools", []),
                        connect_timeout=server_config.get("connect_timeout_seconds"),
                        max_concurrent_calls=server_config.get("max_concurrent_calls"),
                        max_result_bytes=server_config.get("max_result_bytes"),
                    )
                except Exception as error:
                    if required:
                        raise
                    logger.warning(
                        "[MCP] Optional server '%s' skipped: %s",
                        server_name,
                        type(error).__name__,
                    )
                    continue

                connected_servers.append(server_name)
                results[server_name] = tools

        except Exception as connection_error:
            cleanup_errors = []

            for server_name in reversed(connected_servers):
                try:
                    await self.disconnect_server(server_name)
                except Exception as cleanup_error:  # noqa: BLE001
                    cleanup_errors.append(cleanup_error)

            if cleanup_errors:
                raise ExceptionGroup(
                    "MCP startup failed and some connections "
                    "could not be cleaned up",
                    [connection_error, *cleanup_errors],
                ) from connection_error

            raise

        return results


    def _register_tools(self, server_name, tools, allowed_tools=None):
        if self.tool_registry is None:
            return

        allow_all = allowed_tools is None or ALLOW_ALL_TOOLS in allowed_tools
        allowed = set(allowed_tools or [])
        seen = set()

        for tool in tools:
            tool_name = tool.get("name")

            if not isinstance(tool_name, str) or not TOOL_NAME_PATTERN.fullmatch(
                tool_name
            ):
                logger.warning(
                    "[MCP] Server '%s': skipped tool with invalid name",
                    server_name,
                )
                continue

            if not allow_all and tool_name not in allowed:
                logger.info(
                    "[MCP] Server '%s': tool '%s' not in allowed_tools",
                    server_name,
                    tool_name,
                )
                continue

            if tool_name in seen:
                logger.warning(
                    "[MCP] Server '%s': skipped duplicate tool '%s'",
                    server_name,
                    tool_name,
                )
                continue

            input_schema = tool.get("input_schema") or {}
            if not self._schema_within_limits(input_schema):
                logger.warning(
                    "[MCP] Server '%s': skipped tool '%s' with an oversized "
                    "input schema",
                    server_name,
                    tool_name,
                )
                continue

            seen.add(tool_name)
            self.tool_registry.register_mcp(
                name=f"{server_name}.{tool_name}",
                server_name=server_name,
                tool_name=tool_name,
                description=tool.get("description", ""),
                input_schema=input_schema,
                idempotent=tool_name in self._idempotent_tools.get(server_name, set()),
            )

    @staticmethod
    def _schema_within_limits(schema):
        try:
            size = len(json.dumps(schema, default=str).encode("utf-8"))
        except (TypeError, ValueError):
            return False
        return size <= MAX_SCHEMA_BYTES and _schema_depth(schema) <= MAX_SCHEMA_DEPTH

    def _unregister_tools(self, server_name):
        if self.tool_registry is None:
            return 0

        return self.tool_registry.unregister_mcp_server(server_name)

    async def list_servers(self):
        return list(self.clients.keys())

    def server_status(self):
        """Each server's name, status (connected, down, disconnected) and reason."""
        return [
            {
                "name": name,
                "status": (
                    "reconnecting"
                    if self.is_reconnecting(name)
                    and getattr(client, "status", "connected") != "connected"
                    else getattr(client, "status", "connected")
                ),
                "error": getattr(client, "error_code", None),
            }
            for name, client in self.clients.items()
        ]

    def result_limit(self, server_name):
        """Largest result in bytes accepted from this server."""
        return self._max_result_bytes.get(server_name) or mcp_max_result_bytes()

    def is_server_available(self, server_name):
        client = self.clients.get(server_name)
        return client is not None and getattr(client, "status", "connected") == "connected"

    async def list_tools(self, server_name):
        client = self._get_client(server_name)
        return await client.list_tools()

    async def call_tool(
        self,
        server_name,
        tool_name,
        arguments=None
    ):
        client = self._get_client(server_name)

        return await client.call_tool(
            tool_name,
            arguments or {}
        )

    def _on_server_lost(self, client):
        """Start reconnecting a server whose connection was lost."""
        name = client.server_name
        if self.clients.get(name) is not client:
            return
        if mcp_reconnect_max_attempts() == 0:
            return
        task = self._reconnect_tasks.get(name)
        if task is not None and not task.done():
            return
        self._reconnect_tasks[name] = asyncio.get_running_loop().create_task(
            self._reconnect(name, client),
            name=f"mcp-reconnect:{name}",
        )

    async def _reconnect(self, name, client):
        """Reconnect with exponential backoff; tools are registered again."""
        delay = mcp_reconnect_initial_delay()
        attempts = mcp_reconnect_max_attempts()

        for attempt in range(1, attempts + 1):
            await asyncio.sleep(delay)
            if self.clients.get(name) is not client:
                return

            last_error = client.connection_error
            try:
                await client.close()
                await client.connect(
                    transport=client.transport,
                    connect_timeout=self._connect_timeouts.get(name),
                )
                tools = await client.list_tools()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                await client.close()
                client.connection_error = (
                    error if isinstance(error, MCPCommunicationError) else last_error
                )
                logger.info(
                    "[MCP] Reconnect %s/%s to '%s' failed: %s",
                    attempt,
                    attempts,
                    name,
                    getattr(error, "code", type(error).__name__),
                )
                delay = min(delay * 2, mcp_reconnect_max_delay())
                continue

            self._unregister_tools(name)
            self._register_tools(name, tools, self._allowed_tools.get(name))
            logger.warning(
                "[MCP] Reconnected to '%s' after %s attempt(s)", name, attempt
            )
            return

        logger.warning(
            "[MCP] Gave up reconnecting to '%s' after %s attempts", name, attempts
        )

    async def _cancel_reconnect(self, name):
        task = self._reconnect_tasks.pop(name, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})

    def is_reconnecting(self, name):
        task = self._reconnect_tasks.get(name)
        return task is not None and not task.done()

    async def disconnect_server(self, server_name):
        client = self._get_client(server_name)
        client.on_lost = None
        await self._cancel_reconnect(server_name)

        try:
            await client.close()
        except MCPCommunicationError:
            raise
        except Exception as error:
            raise MCPCommunicationError(
                f"Failed to disconnect MCP server '{server_name}'.",
                code="mcp_disconnect_failed",
                details={"server_name": server_name},
                cause=error,
            ) from error
        finally:
            self.clients.pop(server_name, None)
            self._unregister_tools(server_name)

    async def close_all(self):
        errors = []

        for client in self.clients.values():
            client.on_lost = None
        for server_name in list(self._reconnect_tasks):
            await self._cancel_reconnect(server_name)

        for server_name, client in reversed(list(self.clients.items())):
            try:
                await client.close()
            except Exception as error:  # noqa: BLE001
                if not isinstance(error, MCPCommunicationError):
                    error = MCPCommunicationError(
                        f"Failed to close MCP server '{server_name}'.",
                        code="mcp_close_failed",
                        details={"server_name": server_name},
                        cause=error,
                    )
                errors.append(error)
            finally:
                self.clients.pop(server_name, None)
                self._unregister_tools(server_name)

        # Servers whose connect failed may still be shutting down; finish
        # that too so no process or pipe outlives the manager.
        await wait_for_background_cleanups()

        if errors:
            raise ExceptionGroup(
                "One or more MCP servers could not close cleanly",
                errors
            )

    def _get_client(self, server_name):
        client = self.clients.get(server_name)

        if client is None:
            raise MCPCommunicationError(
                f"Server '{server_name}' is not connected"
            )

        return client

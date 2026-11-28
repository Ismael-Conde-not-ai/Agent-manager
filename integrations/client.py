
import asyncio
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession

from core.exceptions import MCPCommunicationError, ValidationError
from core.limits import mcp_timeout_seconds
from integrations.transports.base import MCPTransport
from integrations.transports.stdio_transport import StdioTransport


class MCPClient:
    """Generic asynchronous client for a single MCP server."""

    def __init__(
        self,
        server_name: str,
        transport: MCPTransport | None = None,
    ):
        if not server_name or not server_name.strip():
            raise ValidationError("Server name cannot be empty.")

        self.server_name = server_name
        self.transport = transport
        self.session: ClientSession | None = None
        self.exit_stack = AsyncExitStack()
        self._connected = False

    async def connect(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        transport: MCPTransport | None = None,
    ) -> None:
        if self._connected:
            raise MCPCommunicationError(
                f"Server '{self.server_name}' is already connected."
            )

        selected_transport = transport or self.transport

        # Backward compatibility with the previous STDIO connection.
        if selected_transport is None and command is not None:
            selected_transport = StdioTransport(
                command=command,
                args=args,
                env=env,
                cwd=cwd,
            )

        if selected_transport is None:
            raise ValidationError(
                "An MCP transport or STDIO command must be provided."
            )

        if not callable(getattr(selected_transport, "open", None)):
            raise ValidationError("Invalid MCP transport.")

        self.transport = selected_transport

        try:
            read_stream, write_stream = (
                await self.exit_stack.enter_async_context(
                    selected_transport.open()
                )
            )

            self.session = await self.exit_stack.enter_async_context(
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=mcp_timeout_seconds(),
                )
            )

            await self.session.initialize()
            self._connected = True

        except MCPCommunicationError:
            await self._reset_after_failure()
            raise
        except asyncio.CancelledError as error:
            # The MCP SDK reports some connection failures (for example an
            # unreachable HTTP server) by cancelling through an anyio cancel
            # scope. Closing the transport exits that scope. If our task is
            # still being cancelled afterwards, the cancel came from outside
            # and must propagate; otherwise it was a connection failure.
            close_error = await self._reset_after_failure()
            task = asyncio.current_task()
            if task is not None and task.cancelling() > 0:
                raise
            cause = close_error or error
            raise MCPCommunicationError(
                f"Failed to connect to MCP server '{self.server_name}'.",
                code="mcp_connection_failed",
                details={"server_name": self.server_name},
                cause=cause,
            ) from cause
        except Exception as error:
            await self._reset_after_failure()
            raise MCPCommunicationError(
                f"Failed to connect to MCP server '{self.server_name}'.",
                code="mcp_initialization_failed",
                details={"server_name": self.server_name},
                cause=error,
            ) from error

    async def _reset_after_failure(self) -> BaseException | None:
        """Close a partly opened connection. Returns the close error, if any."""
        close_error = None
        try:
            await self.exit_stack.aclose()
        except Exception as error:  # noqa: BLE001
            close_error = error
        self.exit_stack = AsyncExitStack()
        self.session = None
        self._connected = False
        return close_error

    async def list_tools(self) -> list[dict[str, Any]]:
        self._ensure_connected()

        response = await self.session.list_tools()

        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.input_schema,
            }
            for tool in response.tools
        ]

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        self._ensure_connected()

        if not tool_name or not tool_name.strip():
            raise ValidationError("Tool name cannot be empty.")

        return await self.session.call_tool(
            tool_name,
            arguments=arguments or {},
            read_timeout_seconds=mcp_timeout_seconds(),
        )

    def _ensure_connected(self) -> None:
        if not self._connected or self.session is None:
            raise MCPCommunicationError(
                f"Server '{self.server_name}' is not connected."
            )

    async def close(self) -> None:
        await self.exit_stack.aclose()
        self.session = None
        self._connected = False
        self.exit_stack = AsyncExitStack()

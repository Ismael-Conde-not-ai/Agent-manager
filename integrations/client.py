
import asyncio
from contextlib import AsyncExitStack
from typing import Any

import anyio
import httpx2
from mcp import ClientSession
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, INVALID_REQUEST, REQUEST_TIMEOUT

from core.exceptions import MCPCommunicationError, ValidationError
from core.limits import (
    mcp_connect_timeout_seconds,
    mcp_max_concurrent_calls,
    mcp_timeout_seconds,
)
from core.logger import logger
from integrations.transports.base import MCPTransport
from integrations.transports.stdio_transport import StdioTransport

# How long close() waits for a connection to shut down before cancelling it.
CLOSE_TIMEOUT_SECONDS = 10
# Extra time on top of the connect timeout before connect() gives up on a
# transport that never even reached the MCP handshake.
CONNECT_DEADLINE_GRACE_SECONDS = 2
# After a failed connect, how long connect() waits for cleanup before
# leaving it to finish in the background. A stuck stdio server can take
# several seconds to exit, and the connection has already failed.
FAILED_CONNECT_CLEANUP_SECONDS = 1

# Owner tasks still cleaning up after a failed connect. Holding them here
# keeps them from being garbage collected before they finish.
_background_cleanups: set[asyncio.Task] = set()


def _finish_in_background(task: asyncio.Task) -> None:
    _background_cleanups.add(task)

    def done(finished):
        _background_cleanups.discard(finished)
        if not finished.cancelled():
            finished.exception()  # Mark any exception as retrieved.

    task.add_done_callback(done)


async def wait_for_background_cleanups(timeout=CLOSE_TIMEOUT_SECONDS) -> None:
    """Wait for failed-connect cleanups, cancelling any still running."""
    pending = {task for task in _background_cleanups if not task.done()}
    if not pending:
        return
    _, still_running = await asyncio.wait(pending, timeout=timeout)
    for task in still_running:
        task.cancel()
    if still_running:
        await asyncio.wait(still_running)

# Errors that mean the server could not be reached or the link broke, as
# opposed to a server that answered but failed to initialise.
CONNECTION_ERRORS = (
    OSError,
    httpx2.TransportError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)


def is_request_timeout(error: BaseException) -> bool:
    """True if the error, or any error inside an exception group, is one."""
    if isinstance(error, MCPError) and error.error.code == REQUEST_TIMEOUT:
        return True
    if isinstance(error, BaseExceptionGroup):
        return any(is_request_timeout(sub) for sub in error.exceptions)
    return False


def is_connection_error(error: BaseException) -> bool:
    """True if the error, or any error inside an exception group, is one."""
    if isinstance(error, CONNECTION_ERRORS):
        return True
    if isinstance(error, BaseExceptionGroup):
        return any(is_connection_error(sub) for sub in error.exceptions)
    return False


class MCPClient:
    """Generic asynchronous client for a single MCP server.

    Each connection is owned by its own background task, which opens the
    transport, holds the session and closes both. The MCP SDK reports a lost
    connection by cancelling the task that opened it; because that task is
    the owner, a failing server can only end its own connection and never
    the caller (for example the API lifespan) or other servers.
    """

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
        self._connected = False
        self._owner: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        # Why the last connection ended unexpectedly, if it did.
        self.connection_error: BaseException | None = None
        # Called with this client when an established connection is lost.
        self.on_lost = None
        # Calls allowed in flight at once; None uses AGENT_MCP_MAX_CONCURRENT_CALLS.
        self.max_concurrent_calls: int | None = None
        self._call_slots: asyncio.Semaphore | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected and self.session is not None

    @property
    def status(self) -> str:
        """connected, down (the connection was lost) or disconnected."""
        if self.is_connected:
            return "connected"
        if self.connection_error is not None:
            return "down"
        return "disconnected"

    @property
    def error_code(self) -> str | None:
        """Why the server is down, as an error code."""
        error = self.connection_error
        if error is None:
            return None
        return getattr(error, "code", None) or type(error).__name__

    async def connect(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        transport: MCPTransport | None = None,
        connect_timeout: float | None = None,
    ) -> None:
        """Connect and initialise the session.

        connect_timeout: seconds allowed for starting the server and the MCP
        handshake (default AGENT_MCP_CONNECT_TIMEOUT_SECONDS). Tool calls
        use their own, separate timeout.
        """
        if self._connected or (self._owner is not None and not self._owner.done()):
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
        self.connection_error = None
        timeout = (
            connect_timeout
            if connect_timeout is not None
            else mcp_connect_timeout_seconds()
        )

        ready = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._owner = asyncio.create_task(
            self._own_connection(selected_transport, ready, self._stop, timeout),
            name=f"mcp-connection:{self.server_name}",
        )

        try:
            done, _ = await asyncio.wait(
                {ready}, timeout=timeout + CONNECT_DEADLINE_GRACE_SECONDS
            )
            if not done:
                # The transport never reached the handshake (for example a
                # server process that hangs before speaking MCP).
                await self._stop_owner(
                    force=True, wait=FAILED_CONNECT_CLEANUP_SECONDS
                )
                raise MCPCommunicationError(
                    f"MCP server '{self.server_name}' did not start within "
                    f"{timeout:g} s.",
                    code="mcp_connect_timeout",
                    details={"server_name": self.server_name, "timeout": timeout},
                )
            ready.result()
        except asyncio.CancelledError:
            # The caller was cancelled while connecting: stop the owner now.
            await self._stop_owner(force=True, wait=FAILED_CONNECT_CLEANUP_SECONDS)
            raise
        except MCPCommunicationError:
            await self._stop_owner(wait=FAILED_CONNECT_CLEANUP_SECONDS)
            raise
        except Exception as error:
            await self._stop_owner(wait=FAILED_CONNECT_CLEANUP_SECONDS)
            if is_request_timeout(error):
                code = "mcp_connect_timeout"
            elif is_connection_error(error):
                code = "mcp_connection_failed"
            else:
                code = "mcp_initialization_failed"
            raise MCPCommunicationError(
                f"Failed to connect to MCP server '{self.server_name}'.",
                code=code,
                details={"server_name": self.server_name},
                cause=error,
            ) from error

    async def _own_connection(self, transport, ready, stop, connect_timeout) -> None:
        """Open, hold and close one connection. Runs as its own task."""
        try:
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await stack.enter_async_context(
                    transport.open()
                )
                # The session default covers initialize and tool discovery;
                # call_tool passes the shorter tool-call timeout itself.
                session = await stack.enter_async_context(
                    ClientSession(
                        read_stream,
                        write_stream,
                        read_timeout_seconds=connect_timeout,
                    )
                )
                await session.initialize()

                self.session = session
                self._connected = True
                if not ready.done():
                    ready.set_result(None)

                await stop.wait()
        except asyncio.CancelledError as error:
            task = asyncio.current_task()
            if task is not None and task.cancelling() > 0:
                # Cancelled on purpose (close timeout or connect cancelled).
                raise
            # Cancelled by the MCP SDK's own cancel scope: the connection
            # failed or was lost.
            self._record_failure(
                ready,
                MCPCommunicationError(
                    (
                        f"Lost connection to MCP server '{self.server_name}'."
                        if ready.done()
                        else f"Failed to connect to MCP server '{self.server_name}'."
                    ),
                    code=(
                        "mcp_connection_lost"
                        if ready.done()
                        else "mcp_connection_failed"
                    ),
                    details={"server_name": self.server_name},
                    cause=error,
                ),
            )
        except Exception as error:  # noqa: BLE001
            self._record_failure(ready, error)
        finally:
            self.session = None
            self._connected = False

    def _record_failure(self, ready, error) -> None:
        if not ready.done():
            ready.set_exception(error)
            return
        if self._stop is not None and self._stop.is_set():
            # Errors while closing on request are logged, not raised. After a
            # known loss they are expected, so they are only informational.
            log = logger.info if self.connection_error is not None else logger.warning
            log(
                "[MCP] Server '%s' did not close cleanly: %s",
                self.server_name,
                type(error).__name__,
            )
            return
        if not isinstance(error, MCPCommunicationError):
            error = MCPCommunicationError(
                f"Lost connection to MCP server '{self.server_name}'.",
                code="mcp_connection_lost",
                details={"server_name": self.server_name},
                cause=error,
            )
        self.connection_error = error
        logger.warning(
            "[MCP] Lost connection to server '%s': %s",
            self.server_name,
            error.code,
        )
        self._notify_lost()

    async def _stop_owner(self, force=False, wait=None) -> None:
        """Stop the owner task.

        wait: if given, wait at most this long and then let the owner finish
        its cleanup in the background instead of cancelling it again.
        """
        owner = self._owner
        if owner is None:
            return
        if self._stop is not None:
            self._stop.set()
        if force and not owner.done():
            owner.cancel()
        done, _ = await asyncio.wait(
            {owner}, timeout=CLOSE_TIMEOUT_SECONDS if wait is None else wait
        )
        if not done and wait is not None:
            _finish_in_background(owner)
            self._owner = None
            self.session = None
            self._connected = False
            return
        if not done:
            logger.warning(
                "[MCP] Server '%s' did not close within %s s; cancelling",
                self.server_name,
                CLOSE_TIMEOUT_SECONDS,
            )
            owner.cancel()
            await asyncio.wait({owner})
        if not owner.cancelled():
            owner.exception()  # Mark any exception as retrieved.
        self._owner = None
        self.session = None
        self._connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        self._ensure_connected()

        response = await self._request(self.session.list_tools())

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

        slots = self._slots()
        timeout = mcp_timeout_seconds()
        try:
            await asyncio.wait_for(slots.acquire(), timeout=timeout)
        except TimeoutError:
            raise MCPCommunicationError(
                f"MCP server '{self.server_name}' is busy: no free call slot "
                f"within {timeout:g} s.",
                code="mcp_busy",
                details={
                    "server_name": self.server_name,
                    "max_concurrent_calls": self._slot_limit,
                },
                retryable=True,
            ) from None
        try:
            return await self._request(
                self.session.call_tool(
                    tool_name,
                    arguments=arguments or {},
                    read_timeout_seconds=timeout,
                )
            )
        finally:
            slots.release()

    def _slots(self) -> asyncio.Semaphore:
        if self._call_slots is None:
            self._slot_limit = self.max_concurrent_calls or mcp_max_concurrent_calls()
            self._call_slots = asyncio.Semaphore(self._slot_limit)
        return self._call_slots

    async def _request(self, request):
        """Await a session request and detect a lost connection.

        A closed connection or an expired HTTP session marks the server down,
        so later calls fail fast instead of each discovering it again. Other
        errors, including timeouts, leave the server up.
        """
        try:
            return await request
        except asyncio.CancelledError as error:
            task = asyncio.current_task()
            if task is not None and task.cancelling() > 0:
                raise
            raise self._lost(error, "mcp_connection_lost") from error
        except MCPError as error:
            code = error.error.code
            message = (error.error.message or "").lower()
            if code == CONNECTION_CLOSED:
                raise self._lost(error, "mcp_connection_lost") from error
            if code == INVALID_REQUEST and "session" in message:
                raise self._lost(error, "mcp_session_expired") from error
            raise
        except Exception as error:
            if is_connection_error(error):
                raise self._lost(error, "mcp_connection_lost") from error
            raise

    def _lost(self, cause, code) -> MCPCommunicationError:
        """Mark the connection lost and build the error to raise."""
        error = MCPCommunicationError(
            (
                f"MCP server '{self.server_name}' session expired."
                if code == "mcp_session_expired"
                else f"Lost connection to MCP server '{self.server_name}'."
            ),
            code=code,
            details={"server_name": self.server_name},
            cause=cause,
        )
        was_connected = self._connected
        if was_connected:
            logger.warning(
                "[MCP] Server '%s' marked down: %s", self.server_name, code
            )
        self.connection_error = error
        self._connected = False
        # Let the owner task close the broken transport in the background.
        if self._stop is not None:
            self._stop.set()
        if was_connected:
            self._notify_lost()
        return error

    def _notify_lost(self) -> None:
        if self.on_lost is None:
            return
        try:
            self.on_lost(self)
        except Exception:  # noqa: BLE001
            logger.exception("[MCP] on_lost callback failed")

    def _ensure_connected(self) -> None:
        if not self._connected or self.session is None:
            raise MCPCommunicationError(
                f"Server '{self.server_name}' is not connected.",
                code="mcp_not_connected",
                details={
                    "server_name": self.server_name,
                    "status": self.status,
                    "reason": self.error_code,
                },
            )

    async def close(self) -> None:
        """Close the connection. Never raises for a connection already lost."""
        await self._stop_owner()
        self.connection_error = None


import json
from typing import Any

from mcp.shared.exceptions import MCPError
from mcp.types import REQUEST_TIMEOUT

from integrations.argument_validator import MCPArgumentValidator, MCPToolExecutionError
from integrations.manager import MCPManager
from core.exceptions import (
    AgentError,
    MCPCommunicationError,
    ToolExecutionError,
    ValidationError,
)
from core.contracts import ErrorCategory, ErrorInfo
from core.limits import mcp_max_result_bytes
from core.metrics import metrics
from tools.registry import ToolRegistry

# Whether repeating a failed MCP call is safe, by error code. A call that
# may have reached the server (a timeout or a connection lost mid-call) is
# only retryable for tools marked idempotent in config, because a timed-out
# call keeps running on the server.
_NEVER_SENT = {"mcp_not_connected", "mcp_session_expired", "mcp_busy"}
_MAYBE_EXECUTED = {"mcp_timeout", "mcp_connection_lost"}


def is_retryable(code: str, idempotent: bool) -> bool:
    if code in _NEVER_SENT:
        return True
    if code in _MAYBE_EXECUTED:
        return idempotent
    return False


class ToolExecutionService:
    """
    Centraliza la ejecución de herramientas locales y MCP.
    Los agentes no necesitan conocer el tipo de herramienta.
    """

    def __init__(
        self,
        tool_registry: ToolRegistry,
        mcp_manager: MCPManager,
    ):
        self.tool_registry = tool_registry
        self.mcp_manager = mcp_manager
        self.argument_validator = MCPArgumentValidator()

    async def execute(
        self,
        tool_name: str,
        agent: Any = None,
        arguments: dict | None = None,
    ) -> Any:
        """Run a tool (see _execute), counting and timing the call."""
        tool = self.tool_registry.get_tool(tool_name)
        source = tool.get("type", "unknown") if tool else "unknown"
        with metrics.timer("tool_calls", tool=tool_name, source=source) as labels:
            try:
                result = await self._execute(tool_name, agent, arguments)
            except AgentError as error:
                labels["outcome"] = error.code
                raise
            if isinstance(result, dict) and result.get("success") is False:
                error = result.get("error") or {}
                labels["outcome"] = (
                    error.get("code", "failed") if isinstance(error, dict) else "failed"
                )
            return result

    async def _execute(
        self,
        tool_name: str,
        agent: Any = None,
        arguments: dict | None = None,
    ) -> Any:
        """
        Ejecuta una herramienta según su tipo.

        Las herramientas locales conservan su interfaz actual:
            handler(agent)

        Las herramientas MCP reciben:
            arguments
        """

        tool = self.tool_registry.get_tool(tool_name)

        if tool is None:
            raise ValidationError(
                f"Tool '{tool_name}' is not registered.",
                code="unknown_tool",
            )

        tool_type = tool.get("type")

        if tool_type == "local":
            try:
                return self.tool_registry.execute(
                    tool_name,
                    agent,
                )
            except Exception as error:
                raise ToolExecutionError(
                    f"Tool '{tool_name}' failed.",
                    code="local_tool_failed",
                    details={"tool_name": tool_name},
                    cause=error,
                ) from error

        if tool_type == "mcp":
            tool_arguments = {} if arguments is None else arguments

            self.argument_validator.validate(
                arguments=tool_arguments,
                input_schema=tool.get("input_schema", {})
            )
            idempotent = bool(tool.get("idempotent", False))
            details = {"tool_name": tool_name, "idempotent": idempotent}
            try:
                result = await self.mcp_manager.call_tool(
                    server_name=tool["server_name"],
                    tool_name=tool["tool_name"],
                    arguments=tool_arguments,
                )
            except MCPCommunicationError as error:
                error.retryable = is_retryable(error.code, idempotent)
                error.details = {**error.details, **details}
                raise
            except MCPError as error:
                if error.error.code == REQUEST_TIMEOUT:
                    raise MCPToolExecutionError(
                        f"MCP tool '{tool_name}' timed out.",
                        code="mcp_timeout",
                        details=details,
                        retryable=is_retryable("mcp_timeout", idempotent),
                        cause=error,
                    ) from error
                raise MCPToolExecutionError(
                    f"Failed to execute MCP tool '{tool_name}'.",
                    code="mcp_call_failed",
                    details=details,
                    retryable=False,
                    cause=error,
                ) from error
            except Exception as error:
                raise MCPToolExecutionError(
                    f"Failed to execute MCP tool '{tool_name}'.",
                    code="mcp_call_failed",
                    details=details,
                    retryable=False,
                    cause=error,
                ) from error

            normalized = self._normalize_mcp_result(result)
            self._check_result_size(tool_name, tool["server_name"], normalized)
            return normalized

        raise ValidationError(
            f"Unsupported tool type: {tool_type}",
            code="unsupported_tool_type",
        )

    def _result_limit(self, server_name):
        limit_for = getattr(self.mcp_manager, "result_limit", None)
        limit = limit_for(server_name) if callable(limit_for) else None
        return limit if isinstance(limit, int) and limit > 0 else mcp_max_result_bytes()

    def _check_result_size(self, tool_name, server_name, normalized):
        size = len(
            json.dumps(normalized.get("result"), default=str).encode("utf-8")
        )
        limit = self._result_limit(server_name)
        if size > limit:
            raise MCPToolExecutionError(
                f"MCP tool '{tool_name}' returned {size} bytes; the limit is "
                f"{limit}.",
                code="mcp_result_too_large",
                details={"tool_name": tool_name, "size": size, "limit": limit},
                # The tool already ran; repeating it would not help.
                retryable=False,
            )

    @staticmethod
    def _normalize_mcp_result(result):
        if result.is_error:
            message = "; ".join(
                getattr(item, "text", str(item))
                for item in result.content
            )
            return {
                "success": False,
                "result": [message] if message else [],
                "source": "mcp",
                "error": ErrorInfo(
                    code="mcp_tool_error",
                    message=message or "MCP tool returned an error.",
                    category=ErrorCategory.TOOL,
                ).model_dump(),
            }

        structured_content = getattr(
            result,
            "structuredContent",
            None
        )

        if structured_content is not None:
            return {
                "success": True,
                "result": structured_content,
                "source": "mcp",
            }

        text_content = [
            item.text
            for item in result.content
            if getattr(item, "text", None) is not None
        ]

        if len(text_content) == 1:
            normalized_result = text_content[0]
        else:
            normalized_result = text_content

        return {
            "success": True,
            "result": normalized_result,
            "source": "mcp",
        }
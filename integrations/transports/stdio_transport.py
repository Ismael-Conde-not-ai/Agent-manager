import sys
from contextlib import AbstractAsyncContextManager
from typing import Any

from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client

# A bare interpreter name means "this Python": it is replaced with the
# interpreter running the API (its virtual environment), rather than
# whatever is first on PATH. A path to an interpreter is kept as written.
BARE_PYTHON_NAMES = {"python", "python3", "python.exe", "python3.exe"}


def resolve_command(command: str) -> str:
    if (
        isinstance(command, str)
        and command.strip().lower() in BARE_PYTHON_NAMES
        and sys.executable
    ):
        return sys.executable
    return command


class StdioTransport:
    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ):
        self.server = StdioServerParameters(
            command=resolve_command(command),
            args=args or [],
            env=env,
            cwd=cwd,
        )

    def open(self) -> AbstractAsyncContextManager[tuple[Any]]:
        return stdio_client(self.server)

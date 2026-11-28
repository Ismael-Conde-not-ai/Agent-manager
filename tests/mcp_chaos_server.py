"""An MCP server that misbehaves on demand, for resilience tests.

Run with no arguments for stdio, or with --http-port N for streamable HTTP.
--startup-delay S waits S seconds before serving.
"""

import argparse
import os
import time

from mcp.server.mcpserver import MCPServer

server = MCPServer(name="chaos-server")


@server.tool()
def echo(text: str) -> str:
    """Return the text."""
    return text


@server.tool()
def pid() -> int:
    """Return this server's process id."""
    return os.getpid()


@server.tool()
def slow(seconds: float) -> str:
    """Block for the given number of seconds, then answer."""
    time.sleep(seconds)
    return f"slept {seconds}"


@server.tool()
def slow_write(path: str, seconds: float) -> str:
    """Sleep, then write a file: a side effect that happens late."""
    time.sleep(seconds)
    with open(path, "w", encoding="utf-8") as file:
        file.write("written")
    return "written"


@server.tool()
def crash() -> str:
    """Kill the server process in the middle of the call."""
    os._exit(1)


@server.tool()
def fail() -> str:
    """Raise an error inside the tool."""
    raise RuntimeError("tool failed on purpose")


@server.tool()
def big(megabytes: int) -> str:
    """Return a large string."""
    return "x" * (megabytes * 1024 * 1024)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--http-port", type=int)
    parser.add_argument(
        "--startup-delay", type=float, default=0,
        help="Seconds to wait before serving, to imitate a slow server.",
    )
    args = parser.parse_args()
    time.sleep(args.startup_delay)
    if args.http_port:
        server.run(
            "streamable-http",
            host="127.0.0.1",
            port=args.http_port,
            streamable_http_path="/mcp",
        )
    else:
        server.run("stdio")

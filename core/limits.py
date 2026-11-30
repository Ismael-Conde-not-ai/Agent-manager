"""Resource limits, read from the environment with safe defaults.

    AGENT_LLM_TIMEOUT_SECONDS       Timeout for one LLM request (default 60).
    AGENT_LLM_MAX_ATTEMPTS          Tries per LLM call when the provider fails
                                    temporarily (429, 5xx, timeout); default 3.
    AGENT_MCP_TIMEOUT_SECONDS       Timeout for one MCP tool call (default 30).
    AGENT_MCP_CONNECT_TIMEOUT_SECONDS  Timeout for starting and initialising
                                    an MCP server (default 60); a server's
                                    connect_timeout_seconds overrides it.
    AGENT_MAX_INPUT_CHARS           Max length of a goal or query (default 2000).
    AGENT_MAX_TOOL_ARGUMENT_BYTES   Max JSON size of MCP tool arguments
                                    (default 65536).
    AGENT_RATE_LIMIT_PER_MINUTE     Max expensive API requests per client per
                                    minute (default 30; 0 disables the limit).
    AGENT_MCP_MAX_CONCURRENT_CALLS  Calls in flight per MCP server (default 10);
                                    a server's max_concurrent_calls overrides it.
    AGENT_MCP_MAX_RESULT_BYTES      Largest MCP tool result accepted (default
                                    5 MB); a server's max_result_bytes overrides it.
    AGENT_MEMORY_MAX_AGE_DAYS       Experiences older than this are dropped when
                                    memory loads (default 0 = kept until the
                                    1,000-entry cap pushes them out).
    AGENT_RAG_MAX_DOCUMENT_BYTES    Largest knowledge document indexed
                                    (default 1 MB); larger files are skipped.
    AGENT_RAG_MAX_DISTANCE          Knowledge chunks farther than this from the
                                    question are not put in prompts (default
                                    1.6, Chroma's default L2 distance; 0 disables).
    AGENT_RAG_SYNC_ON_STARTUP       Sync the knowledge base when the API starts
                                    (default on; 0/false/no/off disables).
    AGENT_MCP_RECONNECT_MAX_ATTEMPTS  Reconnect attempts after a server is lost
                                    (default 20; 0 disables reconnecting).
    AGENT_MCP_RECONNECT_INITIAL_DELAY_SECONDS  First retry delay (default 1).
    AGENT_MCP_RECONNECT_MAX_DELAY_SECONDS      Delay cap; doubles up to it
                                    (default 60).

Values are read on each call so a running process and tests see changes.
"""

import os


def _positive_number(name: str, default: float, *, allow_zero=False) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value < 0 or (value == 0 and not allow_zero):
        return default
    return value


def llm_timeout_seconds() -> float:
    return _positive_number("AGENT_LLM_TIMEOUT_SECONDS", 60)


def llm_max_attempts() -> int:
    return max(1, int(_positive_number("AGENT_LLM_MAX_ATTEMPTS", 3)))


def mcp_timeout_seconds() -> float:
    return _positive_number("AGENT_MCP_TIMEOUT_SECONDS", 30)


def mcp_connect_timeout_seconds() -> float:
    return _positive_number("AGENT_MCP_CONNECT_TIMEOUT_SECONDS", 60)


def max_input_chars() -> int:
    return int(_positive_number("AGENT_MAX_INPUT_CHARS", 2000))


def max_tool_argument_bytes() -> int:
    return int(_positive_number("AGENT_MAX_TOOL_ARGUMENT_BYTES", 65536))


def mcp_max_concurrent_calls() -> int:
    return int(_positive_number("AGENT_MCP_MAX_CONCURRENT_CALLS", 10))


def mcp_max_result_bytes() -> int:
    return int(_positive_number("AGENT_MCP_MAX_RESULT_BYTES", 5 * 1024 * 1024))


def memory_max_age_days() -> float | None:
    value = _positive_number("AGENT_MEMORY_MAX_AGE_DAYS", 0, allow_zero=True)
    return value or None


def rag_max_document_bytes() -> int:
    return int(_positive_number("AGENT_RAG_MAX_DOCUMENT_BYTES", 1024 * 1024))


def rag_max_distance() -> float | None:
    value = _positive_number("AGENT_RAG_MAX_DISTANCE", 1.6, allow_zero=True)
    return value or None


def rag_sync_on_startup() -> bool:
    raw = os.environ.get("AGENT_RAG_SYNC_ON_STARTUP", "")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def mcp_reconnect_max_attempts() -> int:
    return int(
        _positive_number("AGENT_MCP_RECONNECT_MAX_ATTEMPTS", 20, allow_zero=True)
    )


def mcp_reconnect_initial_delay() -> float:
    return _positive_number("AGENT_MCP_RECONNECT_INITIAL_DELAY_SECONDS", 1)


def mcp_reconnect_max_delay() -> float:
    return _positive_number("AGENT_MCP_RECONNECT_MAX_DELAY_SECONDS", 60)


def rate_limit_per_minute() -> int:
    return int(
        _positive_number("AGENT_RATE_LIMIT_PER_MINUTE", 30, allow_zero=True)
    )

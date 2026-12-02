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
    AGENT_WORKFLOW_TIMEOUT_SECONDS  Longest a whole workflow may run (default
                                    300; 0 disables). It then fails with
                                    workflow_timeout.
    AGENT_MAX_CONCURRENT_WORKFLOWS  Workflows running at once (default 4;
                                    0 disables). Beyond it a workflow fails
                                    with workflow_busy (HTTP 503).
    AGENT_MAX_BODY_BYTES            Largest HTTP request body (default 1 MB;
                                    0 disables). Larger bodies get HTTP 413.

Values are read on each call so a running process and tests see changes.
A value that is not a valid number, or is out of range, falls back to the
default; invalid_settings() lists such values so startup can log them and
/system/status can report them.
"""

import os

# name -> (default, whether 0 is allowed). Every numeric setting is listed
# here, so invalid_settings() can check them all.
NUMERIC_SETTINGS = {
    "AGENT_LLM_TIMEOUT_SECONDS": (60, False),
    "AGENT_LLM_MAX_ATTEMPTS": (3, False),
    "AGENT_MCP_TIMEOUT_SECONDS": (30, False),
    "AGENT_MCP_CONNECT_TIMEOUT_SECONDS": (60, False),
    "AGENT_MAX_INPUT_CHARS": (2000, False),
    "AGENT_MAX_TOOL_ARGUMENT_BYTES": (65536, False),
    "AGENT_RATE_LIMIT_PER_MINUTE": (30, True),
    "AGENT_MCP_MAX_CONCURRENT_CALLS": (10, False),
    "AGENT_MCP_MAX_RESULT_BYTES": (5 * 1024 * 1024, False),
    "AGENT_MEMORY_MAX_AGE_DAYS": (0, True),
    "AGENT_RAG_MAX_DOCUMENT_BYTES": (1024 * 1024, False),
    "AGENT_RAG_MAX_DISTANCE": (1.6, True),
    "AGENT_MCP_RECONNECT_MAX_ATTEMPTS": (20, True),
    "AGENT_MCP_RECONNECT_INITIAL_DELAY_SECONDS": (1, False),
    "AGENT_MCP_RECONNECT_MAX_DELAY_SECONDS": (60, False),
    "AGENT_WORKFLOW_TIMEOUT_SECONDS": (300, True),
    "AGENT_MAX_CONCURRENT_WORKFLOWS": (4, True),
    "AGENT_MAX_BODY_BYTES": (1024 * 1024, True),
}

_FLAG_VALUES = {"", "0", "false", "no", "off", "1", "true", "yes", "on"}
_LOG_FORMATS = {"", "text", "json"}


def _parse_number(name: str) -> tuple[float, str | None]:
    """The setting's value and, if the raw value was rejected, why."""
    default, allow_zero = NUMERIC_SETTINGS[name]
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default, None
    try:
        value = float(raw)
    except ValueError:
        return default, "not a number"
    if value != value or value in (float("inf"), float("-inf")):
        return default, "not a finite number"
    if value < 0:
        return default, "negative"
    if value == 0 and not allow_zero:
        return default, "must be greater than 0"
    return value, None


def _positive_number(name: str) -> float:
    return _parse_number(name)[0]


def invalid_settings() -> list[dict]:
    """AGENT_* values that were ignored, each with the default used instead.

    The raw value is cut to 50 characters; these are limits, not secrets.
    """
    problems = []
    for name, (default, _) in NUMERIC_SETTINGS.items():
        _, reason = _parse_number(name)
        if reason:
            problems.append(_problem(name, reason, default))
    flag = os.environ.get("AGENT_RAG_SYNC_ON_STARTUP", "").strip().lower()
    if flag not in _FLAG_VALUES:
        problems.append(
            _problem("AGENT_RAG_SYNC_ON_STARTUP", "not on/off", "on")
        )
    log_format = os.environ.get("AGENT_LOG_FORMAT", "").strip().lower()
    if log_format not in _LOG_FORMATS:
        problems.append(
            _problem("AGENT_LOG_FORMAT", "not text or json", "text")
        )
    return problems


def _problem(name, reason, default) -> dict:
    return {
        "name": name,
        "value": os.environ.get(name, "")[:50],
        "reason": reason,
        "default_used": default,
    }


def llm_timeout_seconds() -> float:
    return _positive_number("AGENT_LLM_TIMEOUT_SECONDS")


def llm_max_attempts() -> int:
    return max(1, int(_positive_number("AGENT_LLM_MAX_ATTEMPTS")))


def mcp_timeout_seconds() -> float:
    return _positive_number("AGENT_MCP_TIMEOUT_SECONDS")


def mcp_connect_timeout_seconds() -> float:
    return _positive_number("AGENT_MCP_CONNECT_TIMEOUT_SECONDS")


def max_input_chars() -> int:
    return int(_positive_number("AGENT_MAX_INPUT_CHARS"))


def max_tool_argument_bytes() -> int:
    return int(_positive_number("AGENT_MAX_TOOL_ARGUMENT_BYTES"))


def mcp_max_concurrent_calls() -> int:
    return int(_positive_number("AGENT_MCP_MAX_CONCURRENT_CALLS"))


def mcp_max_result_bytes() -> int:
    return int(_positive_number("AGENT_MCP_MAX_RESULT_BYTES"))


def memory_max_age_days() -> float | None:
    value = _positive_number("AGENT_MEMORY_MAX_AGE_DAYS")
    return value or None


def rag_max_document_bytes() -> int:
    return int(_positive_number("AGENT_RAG_MAX_DOCUMENT_BYTES"))


def rag_max_distance() -> float | None:
    value = _positive_number("AGENT_RAG_MAX_DISTANCE")
    return value or None


def rag_sync_on_startup() -> bool:
    raw = os.environ.get("AGENT_RAG_SYNC_ON_STARTUP", "")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def mcp_reconnect_max_attempts() -> int:
    return int(
        _positive_number("AGENT_MCP_RECONNECT_MAX_ATTEMPTS")
    )


def mcp_reconnect_initial_delay() -> float:
    return _positive_number("AGENT_MCP_RECONNECT_INITIAL_DELAY_SECONDS")


def mcp_reconnect_max_delay() -> float:
    return _positive_number("AGENT_MCP_RECONNECT_MAX_DELAY_SECONDS")


def rate_limit_per_minute() -> int:
    return int(
        _positive_number("AGENT_RATE_LIMIT_PER_MINUTE")
    )


def workflow_timeout_seconds() -> float | None:
    value = _positive_number("AGENT_WORKFLOW_TIMEOUT_SECONDS")
    return value or None


def max_concurrent_workflows() -> int | None:
    value = int(_positive_number("AGENT_MAX_CONCURRENT_WORKFLOWS"))
    return value or None


def max_body_bytes() -> int | None:
    value = int(_positive_number("AGENT_MAX_BODY_BYTES"))
    return value or None

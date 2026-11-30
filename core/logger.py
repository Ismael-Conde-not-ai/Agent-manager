"""Application logging.

Every module logs through the "agent" logger. Nothing is written until an
entry point calls configure_logging(), which sends the root logger and
uvicorn's error logger to one rotating file:

    2026-11-30T14:05:12.345Z INFO agent.orchestrator [req=- wf=-] message

Times are UTC; the bracket names the request and workflow the line belongs
to ("-" outside one). Tracebacks stay with their entry: continuation lines
start with "  | ". AGENT_LOG_FORMAT=json writes one JSON object per line
instead.

Messages are made safe before they are written: control characters
(newlines included) are escaped, so text from a user or a tool can never
forge a separate log line, and a message longer than MAX_MESSAGE_CHARS is
cut. Log goals and plans through excerpt() and plan_summary().
"""

import json
import logging
import os
import re
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from core.workflow_context import current_request_id, current_workflow_id

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_FILE = PROJECT_ROOT / "logs" / "agent.log"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUP_COUNT = 5
# Third-party loggers that log request details (URLs, MCP session IDs)
# at INFO. Only their warnings and errors reach the log file.
QUIET_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2", "mcp")
# uvicorn's own loggers do not propagate to the root logger. Its error
# logger (startup, shutdown, server errors) is added to the file; its
# access logger is not, because the API logs each request itself, with
# its duration and request id.
UVICORN_LOGGERS = ("uvicorn",)
# Longest message written; longer ones are cut.
MAX_MESSAGE_CHARS = 2000
# How much of a goal or other user text a log line shows.
EXCERPT_CHARS = 200
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}

logger = logging.getLogger("agent")
# Silent until an entry point configures logging, so importing modules
# (for example in tests) never writes to the real log file.
logger.addHandler(logging.NullHandler())

_file_handler = None


def get_log_file() -> Path:
    """Log path: AGENT_LOG_FILE when set, else logs/agent.log in the project."""
    configured = os.environ.get("AGENT_LOG_FILE")
    return Path(configured) if configured else DEFAULT_LOG_FILE


def safe_message(message: str) -> str:
    """Escape control characters and cap the length of a log message."""
    message = _CONTROL_CHARACTERS.sub(
        lambda match: _ESCAPES.get(match.group(), f"\\x{ord(match.group()):02x}"),
        message,
    )
    if len(message) > MAX_MESSAGE_CHARS:
        cut = len(message) - MAX_MESSAGE_CHARS
        message = f"{message[:MAX_MESSAGE_CHARS]}... [{cut} more chars]"
    return message


def excerpt(text, limit: int = EXCERPT_CHARS) -> str:
    """User text for a log line: its start, quoted, and its full length."""
    text = str(text)
    shown = text if len(text) <= limit else text[:limit] + "..."
    return f"{shown!r} ({len(text)} chars)"


def plan_summary(plan) -> str:
    """A plan for a log line: its step count and actions, not its text."""
    steps = getattr(plan, "steps", plan) or []
    actions = []
    for step in steps:
        action = getattr(step, "action", None)
        if action is None and isinstance(step, dict):
            action = step.get("action")
        actions.append(str(action))
    return f"{len(actions)} steps: {', '.join(actions)}"


def source_name(record: logging.LogRecord) -> str:
    """agent.<module> for our own lines, the logger name for others."""
    if record.name == "agent":
        return f"agent.{record.module}"
    return record.name


def _utc_time(record: logging.LogRecord) -> str:
    moment = datetime.fromtimestamp(record.created, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


class ContextFilter(logging.Filter):
    """Stamp each record with the current request and workflow ids."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "request_id", None) is None:
            record.request_id = current_request_id()
        if getattr(record, "workflow_id", None) is None:
            record.workflow_id = current_workflow_id()
        return True


class TextFormatter(logging.Formatter):
    """One readable entry per record; tracebacks indented under it."""

    def format(self, record: logging.LogRecord) -> str:
        message = safe_message(record.getMessage())
        line = (
            f"{_utc_time(record)} {record.levelname} {source_name(record)} "
            f"[req={getattr(record, 'request_id', None) or '-'} "
            f"wf={getattr(record, 'workflow_id', None) or '-'}] {message}"
        )
        details = []
        if record.exc_info:
            details.append(self.formatException(record.exc_info))
        if record.stack_info:
            details.append(self.formatStack(record.stack_info))
        for block in details:
            line += "".join(f"\n  | {part}" for part in block.splitlines())
        return line


class JsonFormatter(logging.Formatter):
    """One JSON object per line (AGENT_LOG_FORMAT=json)."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": _utc_time(record),
            "level": record.levelname,
            "logger": source_name(record),
            "request_id": getattr(record, "request_id", None),
            "workflow_id": getattr(record, "workflow_id", None),
            "message": safe_message(record.getMessage()),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


def make_formatter() -> logging.Formatter:
    """The formatter AGENT_LOG_FORMAT asks for (text unless "json")."""
    if os.environ.get("AGENT_LOG_FORMAT", "").strip().lower() == "json":
        return JsonFormatter()
    return TextFormatter()


def prepare_handler(handler: logging.Handler) -> logging.Handler:
    """Give a handler the configured format and the request/workflow ids."""
    handler.setFormatter(make_formatter())
    handler.addFilter(ContextFilter())
    return handler


def configure_logging() -> Path:
    """Attach a rotating file handler to the root and uvicorn loggers once."""
    global _file_handler

    log_file = get_log_file()
    if _file_handler is not None:
        return Path(_file_handler.baseFilename)

    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_file,
        maxBytes=MAX_LOG_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    prepare_handler(handler)

    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in UVICORN_LOGGERS:
        logging.getLogger(name).addHandler(handler)

    _file_handler = handler
    return log_file

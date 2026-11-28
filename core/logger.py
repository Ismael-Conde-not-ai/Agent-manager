import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_FILE = PROJECT_ROOT / "logs" / "agent.log"
LOG_FORMAT = "%(asctime)s - %(message)s"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUP_COUNT = 5
# Third-party loggers that log request details (URLs, MCP session IDs)
# at INFO. Only their warnings and errors reach the log file.
QUIET_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2", "mcp")

logger = logging.getLogger("agent")
# Silent until an entry point configures logging, so importing modules
# (for example in tests) never writes to the real log file.
logger.addHandler(logging.NullHandler())

_file_handler = None


def get_log_file() -> Path:
    """Log path: AGENT_LOG_FILE when set, else logs/agent.log in the project."""
    configured = os.environ.get("AGENT_LOG_FILE")
    return Path(configured) if configured else DEFAULT_LOG_FILE


def configure_logging() -> Path:
    """Attach a rotating file handler to the root logger once."""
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
    handler.setFormatter(logging.Formatter(LOG_FORMAT))

    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    _file_handler = handler
    return log_file

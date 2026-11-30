"""Safe JSON persistence and project-relative paths."""

import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from core.logger import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def project_path(*parts) -> str:
    """A path inside the project, independent of the working directory."""
    return str(PROJECT_ROOT.joinpath(*parts))


def data_path(*parts) -> str:
    """A path under the runtime data directory.

    That is data/ in the project, or AGENT_DATA_DIR when set (tests point
    it at a temp dir). Used by the knowledge and memory stores.
    """
    root = os.environ.get("AGENT_DATA_DIR") or project_path("data")
    return os.path.join(root, *parts)


def atomic_write_json(path, data, *, indent=4, ensure_ascii=False) -> None:
    """Write JSON so the file is either the old or the new version.

    The data goes to a temporary file in the same directory, which then
    replaces the target in one step. A crash mid-write leaves the
    previous file intact instead of a truncated one.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    file_descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=indent, ensure_ascii=ensure_ascii)
            file.flush()
            os.fsync(file.fileno())
        _replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def load_json_or_quarantine(path, expected_type, label):
    """Return the file's JSON, or an empty expected_type.

    A missing file is simply empty. A file that is not valid JSON, or not
    the expected type, is renamed to <name>.corrupt-<timestamp> so the next
    save cannot overwrite it, and the store starts empty. The error is
    logged with label, which names the store.
    """
    if not os.path.exists(path):
        return expected_type()
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        if isinstance(data, expected_type):
            return data
        reason = f"expected a JSON {expected_type.__name__}"
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        reason = type(error).__name__
    except OSError as error:
        # Unreadable but maybe fine (locked): start empty, keep the file.
        logger.error("Could not read %s (%s); starting empty", label, type(error).__name__)
        return expected_type()

    target = quarantine_file(path)
    logger.error("%s was damaged (%s); moved to %s", label, reason, target.name)
    return expected_type()


# Windows refuses to replace a file another handle has open (a reader, an
# antivirus scan); such a lock lasts milliseconds, so retry briefly.
_REPLACE_ATTEMPTS = 5
_REPLACE_DELAY_SECONDS = 0.05


def _replace(source, target):
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_DELAY_SECONDS * (attempt + 1))


def quarantine_file(path) -> Path:
    """Move an unreadable file aside so nothing overwrites it."""
    path = Path(path)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    os.replace(path, target)
    return target

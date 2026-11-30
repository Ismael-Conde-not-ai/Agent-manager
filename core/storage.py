"""Safe JSON persistence and project-relative paths."""

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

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
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def quarantine_file(path) -> Path:
    """Move an unreadable file aside so nothing overwrites it."""
    path = Path(path)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    os.replace(path, target)
    return target

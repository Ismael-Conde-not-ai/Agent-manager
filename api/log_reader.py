"""Read the newest log entries, filtered, without loading the whole file.

An entry is one log line plus its traceback continuation lines ("  | ").
Lines in the text format, JSON lines and lines written before Phase 6
(no level or ids) are all understood; older lines only match when no
filter is given.
"""

import json
import os
import re

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_HEADER = re.compile(
    r"^\S+ (?P<level>[A-Z]+) \S+ \[req=(?P<request_id>\S+) wf=(?P<workflow_id>\S+)\] "
)
_CONTINUATION = "  | "
_CHUNK_BYTES = 64 * 1024


def _lines_from_end(path):
    """The file's lines, last first, read in chunks from the end."""
    with open(path, "rb") as file:
        file.seek(0, os.SEEK_END)
        position = file.tell()
        remainder = b""
        while position > 0:
            size = min(_CHUNK_BYTES, position)
            position -= size
            file.seek(position)
            block = file.read(size) + remainder
            parts = block.split(b"\n")
            remainder = parts[0]  # may be the end of an earlier line
            for part in reversed(parts[1:]):
                if part.strip():
                    yield part.decode("utf-8", errors="replace").rstrip("\r")
        if remainder.strip():
            yield remainder.decode("utf-8", errors="replace").rstrip("\r")


def parse_header(line):
    """(level, request_id, workflow_id) of an entry's first line; Nones
    when the line has no such fields (older lines)."""
    if line.startswith("{"):
        try:
            entry = json.loads(line)
        except ValueError:
            return None, None, None
        return entry.get("level"), entry.get("request_id"), entry.get("workflow_id")
    match = _HEADER.match(line)
    if not match:
        return None, None, None
    request_id = match["request_id"] if match["request_id"] != "-" else None
    workflow_id = match["workflow_id"] if match["workflow_id"] != "-" else None
    return match["level"], request_id, workflow_id


def matches(line, level=None, request_id=None, workflow_id=None):
    if level is None and request_id is None and workflow_id is None:
        return True
    entry_level, entry_request, entry_workflow = parse_header(line)
    if level is not None and LEVELS.get(entry_level, -1) < LEVELS[level]:
        return False
    if request_id is not None and entry_request != request_id:
        return False
    if workflow_id is not None and entry_workflow != workflow_id:
        return False
    return True


def read_entries(path, limit=20, level=None, request_id=None, workflow_id=None):
    """The newest `limit` entries matching every filter, oldest first.

    level is a minimum (WARNING also returns ERROR and CRITICAL).
    """
    entries = []
    continuation = []
    for line in _lines_from_end(path):
        if line.startswith(_CONTINUATION):
            continuation.append(line)
            continue
        entry = "\n".join([line, *reversed(continuation)])
        continuation = []
        if matches(line, level, request_id, workflow_id):
            entries.append(entry)
            if len(entries) >= limit:
                break
    entries.reverse()
    return entries

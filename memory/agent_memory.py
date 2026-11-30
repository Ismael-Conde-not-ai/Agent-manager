"""Where each AIagent keeps its long-term memory, and the one-time move of
the legacy shared file data/memory.json."""

import os
import re
from pathlib import Path

from core.logger import logger
from core.storage import atomic_write_json, data_path, load_json_or_quarantine

LEGACY_FILE = "memory.json"


def agent_memory_file(name, data_dir=None):
    """The memory file of the agent called name: <data>/agents/<name>.json.

    Characters other than letters, digits, _ and - become _, so a name can
    never point outside the agents folder.
    """
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", str(name))[:64] or "agent"
    if data_dir is not None:
        return str(Path(data_dir) / "agents" / f"{safe_name}.json")
    return data_path("agents", f"{safe_name}.json")


def migrate_legacy_memory(agent_name, persistent, data_dir=None):
    """Move data/memory.json, once, to where its contents now belong.

    Before Phase 5 every AIagent saved its long_term list to memory.json,
    and other code wrote persistent keys into the same file. Its long_term
    list becomes the memory of agent_name (unless that agent already has a
    file), the other keys go into persistent memory (keys already there
    are kept), and the file is renamed memory.json.migrated.

    Returns a summary dict, or None when there is nothing to migrate.
    """
    root = Path(data_dir) if data_dir is not None else Path(data_path())
    legacy = root / LEGACY_FILE
    if not legacy.exists():
        return None

    data = load_json_or_quarantine(str(legacy), dict, "legacy memory.json")
    summary = {
        "agent": agent_name,
        "long_term_entries": 0,
        "persistent_keys": [],
        "kept_existing_keys": [],
    }

    long_term = data.pop("long_term", None)
    target = Path(agent_memory_file(agent_name, data_dir=str(root)))
    if isinstance(long_term, list) and long_term:
        if target.exists():
            logger.warning(
                "[MEMORY] %s already has a memory file; legacy long_term "
                "entries were not copied (they stay in %s.migrated)",
                agent_name, LEGACY_FILE,
            )
        else:
            atomic_write_json(target, {"long_term": long_term}, indent=2)
            summary["long_term_entries"] = len(long_term)

    for key, value in data.items():
        if persistent.contains(key):
            summary["kept_existing_keys"].append(key)
        else:
            persistent.remember(key, value)
            summary["persistent_keys"].append(key)

    if legacy.exists():  # gone if it was quarantined
        done = root / f"{LEGACY_FILE}.migrated"
        if done.exists():
            done = root / f"{LEGACY_FILE}.migrated-{os.getpid()}"
        os.replace(legacy, done)
        summary["kept_as"] = done.name

    logger.info(
        "[MEMORY] Migrated legacy memory.json: %d long_term entries to agent "
        "%s, persistent keys %s",
        summary["long_term_entries"], agent_name, summary["persistent_keys"],
    )
    return summary

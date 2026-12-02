"""The combined system status behind GET /system/status.

Each part of the system is checked and reported. Any problem makes the
overall status "degraded" and adds a plain reason, so an operator sees
what is wrong without reading the log.
"""

import os
import time
from datetime import UTC, datetime
from pathlib import Path

from api.api_client import RECENT_LLM_CALLS, recent_llm_failure
from core.limits import (
    invalid_settings,
    max_body_bytes,
    max_concurrent_workflows,
    workflow_timeout_seconds,
)
from core.storage import data_path


def quarantined_files(data_dir=None):
    """*.corrupt-* files in the data dir and its agents folder."""
    root = Path(data_dir) if data_dir is not None else Path(data_path())
    found = []
    for folder in (root, root / "agents"):
        if folder.is_dir():
            found += sorted(
                str(path.relative_to(root)) for path in folder.glob("*.corrupt-*")
            )
    return found


def build_status(application, state, data_dir=None):
    """Status of MCP, knowledge, memory, the data dir, the LLM, settings
    and workflows.

    state: the API's app.state; the lifespan records started_at and
    whether this process holds the data-dir lock (data_lock_held).
    """
    reasons = []
    checks = {}

    servers = application.manager.mcp_manager.server_status()
    down = [server["name"] for server in servers if server["status"] != "connected"]
    checks["mcp"] = {"servers": servers, "down": down}
    if down:
        reasons.append(f"MCP servers not connected: {', '.join(down)}")

    knowledge_base = application.knowledge_base
    last_sync = knowledge_base.last_sync
    checks["knowledge"] = {
        "syncing": knowledge_base.syncing,
        "last_sync": (
            None
            if last_sync is None
            else {
                key: last_sync.get(key)
                for key in ("finished_at", "success", "error")
                if key in last_sync
            }
        ),
        "skipped_documents": (
            len(last_sync["result"].get("skipped", []))
            if last_sync and last_sync.get("success")
            else 0
        ),
    }
    if last_sync is not None and not last_sync.get("success"):
        reasons.append(
            f"Last knowledge sync failed ({last_sync.get('error', 'unknown error')})"
        )

    quarantined = quarantined_files(data_dir)
    checks["memory"] = {
        "experiences": application.memory_manager.experience.count(),
        "persistent_keys": application.memory_manager.persistent_memory_count(),
        "quarantined_files": quarantined,
    }
    if quarantined:
        reasons.append(
            f"{len(quarantined)} damaged file(s) set aside in the data dir; "
            "inspect and remove them"
        )

    lock_held = getattr(state, "data_lock_held", None)
    checks["data_dir"] = {"path": data_path(), "lock_held": lock_held}
    if lock_held is False:
        reasons.append("Another process is using the data dir")

    llm_configured = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    failing = recent_llm_failure()
    checks["llm"] = {
        "provider": "gemini",
        "api_key_configured": llm_configured,
        "recent_calls_failing": failing is not None,
    }
    if not llm_configured:
        reasons.append("GEMINI_API_KEY is not set; research, planning and evaluation will fail")
    if failing:
        reasons.append(
            f"The last {RECENT_LLM_CALLS} LLM calls all failed (last error: {failing})"
        )

    invalid = invalid_settings()
    checks["settings"] = {"invalid": invalid}
    if invalid:
        reasons.append(
            "Invalid settings ignored, defaults used: "
            + ", ".join(problem["name"] for problem in invalid)
        )

    orchestrator = application.orchestrator
    checks["workflows"] = {
        "running": orchestrator.active_workflows,
        "max_concurrent": max_concurrent_workflows(),
        "timeout_seconds": workflow_timeout_seconds(),
        "max_body_bytes": max_body_bytes(),
    }

    started = getattr(state, "started_at", None)
    return {
        "status": "degraded" if reasons else "ok",
        "reasons": reasons,
        "started_at": (
            datetime.fromtimestamp(started, UTC).isoformat() if started else None
        ),
        "uptime_seconds": round(time.time() - started) if started else None,
        "checks": checks,
    }

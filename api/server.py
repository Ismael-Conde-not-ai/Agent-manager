import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from agents.agent import AIagent
from core.config_loader import load_agent_config
from core.composition import create_application
from integrations.argument_validator import MCPArgumentValidationError
from integrations.config_loader import MCPConfigLoader
from core.contracts import ErrorCategory
from core.exceptions import (
    AgentError,
    InternalAgentError,
    MCPCommunicationError,
    PlanningError,
    ValidationError,
)
from core.limits import (
    invalid_settings,
    llm_timeout_seconds,
    max_body_bytes,
    max_concurrent_workflows,
    max_input_chars,
    mcp_timeout_seconds,
    rag_sync_on_startup,
    rate_limit_per_minute,
    workflow_timeout_seconds,
)
from core.metrics import metrics
from core.process_lock import DataDirLock
from core.storage import data_path
from memory.agent_memory import find_unused_data_files, migrate_legacy_memory
from core.logger import configure_logging, get_log_file, logger
from api.log_reader import read_entries
from api.observability import observe_requests
from api.status import build_status
from api.security import get_allowed_hosts, require_api_key
from api.limits import (
    BodySizeLimitMiddleware,
    check_tool_arguments_size,
    goal_param,
    query_param,
    rate_limit,
)
application = create_application()
manager = application.manager
orchestrator = application.orchestrator

agent = None

research_agent = application.research_agent
planner_agent = application.planner_agent
executor_agent = application.executor_agent
evaluator_agent = application.evaluator_agent

# How long shutdown waits for a startup knowledge sync still running.
STARTUP_SYNC_SHUTDOWN_WAIT_SECONDS = 10


def _startup_knowledge_sync():
    """Sync the knowledge base; a failure is logged, never raised."""
    try:
        result = application.knowledge_base.sync()
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "[API] Startup knowledge sync failed: %s", type(error).__name__,
            exc_info=error,
        )
        return
    logger.info(
        "[API] Knowledge sync: %d added, %d updated, %d deleted, "
        "%d repaired, %d skipped",
        *(len(result[key]) for key in ("added", "updated", "deleted", "repaired", "skipped")),
    )


def _log_invalid_settings():
    """Warn about each AGENT_* value that was ignored (a typo, say)."""
    for problem in invalid_settings():
        logger.warning(
            "[API] Invalid setting %s=%r (%s); using the default %s",
            problem["name"],
            problem["value"],
            problem["reason"],
            problem["default_used"],
        )


def _log_startup_summary():
    """One line saying how this process runs (never a secret's value)."""
    servers = manager.mcp_manager.server_status()
    logger.info(
        "[API] Started: data_dir=%s log_file=%s log_format=%s "
        "mcp_servers=%s rag_sync_on_startup=%s llm_timeout=%gs "
        "mcp_timeout=%gs max_input_chars=%d rate_limit_per_minute=%d "
        "workflow_timeout=%s max_concurrent_workflows=%s max_body_bytes=%s "
        "invalid_settings=%d api_key=%s gemini_key=%s",
        data_path(),
        get_log_file(),
        os.environ.get("AGENT_LOG_FORMAT", "text") or "text",
        ",".join(f"{s['name']}:{s['status']}" for s in servers) or "none",
        rag_sync_on_startup(),
        llm_timeout_seconds(),
        mcp_timeout_seconds(),
        max_input_chars(),
        rate_limit_per_minute(),
        f"{workflow_timeout_seconds():g}s" if workflow_timeout_seconds() else "off",
        max_concurrent_workflows() or "off",
        max_body_bytes() or "off",
        len(invalid_settings()),
        "set" if os.environ.get("AGENT_API_KEY") else "missing",
        "set" if os.environ.get("GEMINI_API_KEY") else "missing",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Syncs the knowledge base in the background and connects configured MCP
    servers on startup; closes all connections on shutdown.
    """

    configure_logging()
    app.state.started_at = time.time()
    _log_invalid_settings()

    # Memory and knowledge files are not safe for several processes.
    data_lock = DataDirLock(data_path(".agent_manager.lock"))
    app.state.data_lock_held = data_lock.acquire()
    if not app.state.data_lock_held:
        logger.warning(
            "[API] Another Agent Manager process is using %s. Memory and "
            "knowledge files can lose writes; run a single worker.",
            data_path(),
        )

    # One-time move of the legacy shared data/memory.json (Phase 5).
    try:
        migrate_legacy_memory(
            load_agent_config()["name"], application.memory_manager.persistent
        )
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "[API] Legacy memory migration failed: %s", type(error).__name__,
            exc_info=error,
        )
    unused = find_unused_data_files()
    if unused:
        logger.warning(
            "[API] Files in %s that nothing uses (not deleted): %s",
            data_path(), ", ".join(unused),
        )

    # In a worker thread, so the API serves requests meanwhile.
    startup_sync = (
        asyncio.create_task(asyncio.to_thread(_startup_knowledge_sync))
        if rag_sync_on_startup()
        else None
    )

    try:
        config_loader = MCPConfigLoader()

        await manager.mcp_manager.connect_configured_servers(
            config_loader
        )
        _log_startup_summary()

        yield

    finally:
        # A server that failed or was lost must not turn shutdown into an
        # error: log what could not be closed and finish shutting down.
        try:
            await manager.mcp_manager.close_all()
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "[API] Some MCP servers did not close cleanly: %s",
                type(error).__name__,
            )
        if startup_sync is not None and not startup_sync.done():
            await asyncio.wait(
                {startup_sync}, timeout=STARTUP_SYNC_SHUTDOWN_WAIT_SECONDS
            )
        data_lock.release()


app = FastAPI(lifespan=lifespan)
# Inside the host check: a request for an unknown host is refused before
# its body size matters.
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=get_allowed_hosts(),
)
# Added last, so it is outermost: it logs every request, including ones
# the host check rejects, and turns unexpected errors into a JSON 500.
app.middleware("http")(observe_requests)

PROTECTED = [Depends(require_api_key)]
# Routes that call an LLM, embed text or run tools.
EXPENSIVE = [Depends(require_api_key), Depends(rate_limit)]


def _error_status(error: AgentError) -> int:
    if error.code == "workflow_busy":
        return 503
    if error.code == "workflow_timeout":
        return 504
    if isinstance(error, ValidationError):
        return 422
    if error.category.value == "planning":
        return 422
    if error.category.value in {
        "execution",
        "tool",
        "mcp_communication",
        "evaluation",
        "research",
    }:
        return 502
    return 500


@app.exception_handler(AgentError)
async def handle_agent_error(request: Request, error: AgentError):
    logger.error(
        "[API] path=%s category=%s code=%s message=%s",
        request.url.path,
        error.category.value,
        error.code,
        str(error),
        exc_info=error,
    )
    status_code = _error_status(error)
    message = str(error) if status_code != 500 else "Internal server error."
    headers = {"Retry-After": "5"} if status_code == 503 else None
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content={
            "error": {
                "code": error.code,
                "category": error.category.value,
                "message": message,
            }
        },
    )

@app.get("/")
def read_root():
    return {"message": "AI Agent API is running"}

@app.get("/status")
def get_status():
    return {"status":"Agent system ready"}

@app.post("/agent/create", dependencies=PROTECTED)
def create_agent():

    global agent

    config = load_agent_config()
    agent = AIagent(
        name=config["name"],
        goal=config["goal"],
        initial_energy=config["initial_energy"],
        initial_status=config["initial_status"],
        knowledge_base=application.knowledge_base,
        memory_manager=application.memory_manager,
        tool_registry=application.tool_registry,
        tool_execution_service=application.tool_execution_service,
        planner_agent=application.planner_agent,
        executor_agent=application.executor_agent,
        orchestrator=application.orchestrator,
    )
    
    manager.add_agent(agent)

    return {"message":"Agent created from config"}

@app.post("/agent/step", dependencies=EXPENSIVE)
async def run_agent_step():

    if not agent:
        raise HTTPException(status_code=404, detail="Agent not created")
    
    await agent.autonomous_step()

    return{
        "energy":agent.energy,
        "status":agent.status,
        "plan_remaining":agent.plan
    }

@app.get("/agent/status", dependencies=PROTECTED)
def agent_status():

    if not agent:
        raise HTTPException(status_code=404, detail="Agent not created")
    
    return {
        "name":agent.name,
        "goal":agent.goal,
        "energy":agent.energy,
        "status":agent.status,
        "memory":agent.short_term_memory
    }

@app.get("/system/health")
def system_health():
    '''It tells if the system is operational, and which MCP servers are down.'''
    servers = manager.mcp_manager.server_status()
    down = [server["name"] for server in servers if server["status"] != "connected"]
    return{
        "status": "degraded" if down else "running",
        "agent_loaded": agent is not None,
        "mcp": {
            "connected": len(servers) - len(down),
            "down": down,
        },
    }

@app.get("/system/status", dependencies=PROTECTED)
def system_status():
    '''Every part of the system checked: overall ok/degraded with reasons.'''
    return build_status(application, app.state)

@app.get("/system/stats", dependencies=PROTECTED)
def system_stats():
    '''Counts and durations (p50/p95/max ms) since the process started:
    HTTP requests, workflows, LLM calls and tool calls.'''
    return metrics.snapshot()

@app.get("/system/metrics", dependencies=PROTECTED)
def system_metrics ():
    '''Observability of agent metrics'''
    if not agent:
        raise HTTPException(
            status_code=404,
            detail="Agent not initialized",
        )
    
    return{
        "agent_name":agent.name,
        "energy": agent.energy,
        "status":agent.status,
        "memory_entries":len(agent.long_term_memory),
        "remaining_plan_steps": len(agent.plan) if agent.plan else 0
    }

@app.get("/system/logs", dependencies=PROTECTED)
def get_logs(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = None,
    request_id: str | None = Query(None, max_length=64),
    workflow_id: str | None = Query(None, max_length=100),
    limit: int = Query(20, ge=1, le=500),
):
    '''The newest log entries (default 20), oldest first. Filters: a minimum
    level, a request id or a workflow id. An entry keeps its traceback.'''
    try:
        logs = read_entries(
            get_log_file(),
            limit=limit,
            level=level,
            request_id=request_id,
            workflow_id=workflow_id,
        )
        return {"logs": logs}

    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="Log file not found",
        ) from None

@app.post("/research", dependencies=EXPENSIVE)
def research(query: str = Depends(query_param)):
    '''Research agent performs research on a given query'''
    result = research_agent.research(query)

    return{
        "agent": research_agent.name,
        "query": query,
        "result": str(result),
        "sources": list(getattr(result, "sources", [])),
    }

@app.post("/plan", dependencies=EXPENSIVE)
def create_plan(goal: str = Depends(goal_param)):
    '''Planner agent creates a plan based on a given goal'''
    plan_text = planner_agent.create_plan(goal)
    plan = planner_agent.parse_plan(plan_text)
    if plan is None:
        raise PlanningError(
            "Generated plan could not be parsed.",
            code="invalid_plan",
        )

    return{
        "agent": planner_agent.name,
        "goal": goal,
        "plan": (
            [step.model_dump() for step in plan]
            if plan is not None
            else None
        )
    }

@app.post("/workflow/full", dependencies=EXPENSIVE)
async def full_workflow(goal: str = Depends(goal_param)):
    '''Conducts research, creates a plan, and executes it.'''
    if not agent:
        raise HTTPException(status_code=409, detail="No main agent created")
    result = await orchestrator.run(goal, agent)
    if not result.success:
        status_code = 502
        if result.error is not None:
            status_code = _error_status(
                AgentError(
                    result.error.message,
                    code=result.error.code,
                    category=result.error.category,
                )
            )
        return JSONResponse(
            status_code=status_code,
            content=result.to_legacy_dict(),
        )
    return result.to_legacy_dict()

@app.get("/agents", dependencies=PROTECTED)
def list_agents():
    '''Returns a list of all agents managed by the system'''
    return{
        "agents":manager.list_agents()
    }

@app.get("/orchestrator/status", dependencies=PROTECTED)
def orchestrator_status():
    '''Returns the status of the orchestrator and its agents'''
    return{
        "status":"ready",
        "agents":manager.list_agents()
    }

@app.get("/knowledge/search", dependencies=EXPENSIVE)
def knowledge_search(query: str = Depends(query_param)):
    '''Searches the knowledge base for relevant information based on a query'''
    if not agent:
        raise HTTPException(status_code=409, detail="No main agent created")
    
    results = agent.knowledge.search(query, limit=3)
    return {
        "query": query,
        "results": results
    }

@app.post("/knowledge/sync", dependencies=EXPENSIVE)
async def knowledge_sync():
    '''Syncs the knowledge base with the documents folder.'''
    knowledge_base = application.knowledge_base
    if knowledge_base.syncing:
        raise HTTPException(
            status_code=409, detail="A knowledge sync is already running."
        )
    try:
        return await asyncio.to_thread(knowledge_base.sync)
    except Exception as error:
        raise InternalAgentError(
            "Knowledge sync failed.",
            code="knowledge_sync_failed",
            category=ErrorCategory.RESEARCH,
            cause=error,
        ) from error


@app.get("/knowledge/status", dependencies=PROTECTED)
async def knowledge_status():
    '''Index size, the last sync and the consistency report.'''
    return await asyncio.to_thread(application.knowledge_base.status)

# ==========================================
# MEMORY ENDPOINTS
# ==========================================

# Largest JSON value accepted for one persistent memory key.
MAX_PERSISTENT_VALUE_BYTES = 10_000
PERSISTENT_KEY = Path(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")


def _experience_filters(goal, action, source, success, agent, workflow_id):
    return {
        "goal": goal,
        "action": action,
        "source": source,
        "success": success,
        "agent": agent,
        "workflow_id": workflow_id,
    }


@app.get("/memory/experiences", dependencies=PROTECTED)
def list_experiences(
    goal: str | None = Query(None, max_length=2000),
    action: str | None = Query(None, max_length=200),
    source: Literal["local", "mcp"] | None = None,
    success: bool | None = None,
    agent: str | None = Query(None, max_length=100),
    workflow_id: str | None = Query(None, max_length=100),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    '''Stored experiences matching the filters, newest first.'''
    total, experiences = application.memory_manager.list_experiences(
        limit=limit,
        offset=offset,
        **_experience_filters(goal, action, source, success, agent, workflow_id),
    )
    return {"total": total, "experiences": experiences}


@app.delete("/memory/experiences/{experience_id}", dependencies=PROTECTED)
def delete_experience(experience_id: str = Path(max_length=100)):
    '''Deletes one experience, for example a poisoned lesson.'''
    if not application.memory_manager.delete_experience(experience_id):
        raise HTTPException(status_code=404, detail="Experience not found.")
    logger.info("[MEMORY] Experience %s deleted through the API", experience_id)
    return {"deleted": 1}


@app.delete("/memory/experiences", dependencies=PROTECTED)
def delete_experiences(
    goal: str | None = Query(None, max_length=2000),
    action: str | None = Query(None, max_length=200),
    source: Literal["local", "mcp"] | None = None,
    success: bool | None = None,
    agent: str | None = Query(None, max_length=100),
    workflow_id: str | None = Query(None, max_length=100),
):
    '''Deletes every experience matching all filters (at least one).'''
    filters = _experience_filters(goal, action, source, success, agent, workflow_id)
    if all(value is None for value in filters.values()):
        raise HTTPException(
            status_code=422, detail="Give at least one filter to delete by."
        )
    deleted = application.memory_manager.delete_experiences(**filters)
    logger.info(
        "[MEMORY] %d experiences deleted through the API (filters: %s)",
        deleted, sorted(k for k, v in filters.items() if v is not None),
    )
    return {"deleted": deleted}


@app.get("/memory/persistent", dependencies=PROTECTED)
def list_persistent_memories():
    '''All persistent memory keys and values.'''
    return {"memories": application.memory_manager.get_persistent_memories()}


@app.get("/memory/persistent/{key}", dependencies=PROTECTED)
def get_persistent_memory(key: str = PERSISTENT_KEY):
    memories = application.memory_manager.get_persistent_memories()
    if key not in memories:
        raise HTTPException(status_code=404, detail="Memory key not found.")
    return {"key": key, "value": memories[key]}


@app.put("/memory/persistent/{key}", dependencies=PROTECTED)
def put_persistent_memory(
    key: str = PERSISTENT_KEY,
    value: Any = Body(..., embed=True),
):
    '''Sets a persistent memory value (any JSON, up to 10 KB).'''
    size = len(json.dumps(value).encode("utf-8"))
    if size > MAX_PERSISTENT_VALUE_BYTES:
        raise HTTPException(
            status_code=422,
            detail=f"Value is {size} bytes; the limit is {MAX_PERSISTENT_VALUE_BYTES}.",
        )
    application.memory_manager.remember_persistently(key, value)
    logger.info("[MEMORY] Persistent key %s set through the API", key)
    return {"key": key, "value": value}


@app.delete("/memory/persistent/{key}", dependencies=PROTECTED)
def delete_persistent_memory(key: str = PERSISTENT_KEY):
    if not application.memory_manager.forget_persistently(key):
        raise HTTPException(status_code=404, detail="Memory key not found.")
    logger.info("[MEMORY] Persistent key %s deleted through the API", key)
    return {"deleted": 1}

# ==========================================
# MCP ENDPOINTS
# ==========================================

@app.get("/mcp/servers", dependencies=PROTECTED)
async def list_mcp_servers():
    """Returns all currently connected MCP servers."""

    servers = manager.mcp_manager.server_status()

    return {
        "connected_servers": [
            server["name"] for server in servers if server["status"] == "connected"
        ],
        "servers": servers,
        "total": len(servers)
    }


@app.get("/mcp/tools", dependencies=PROTECTED)
def list_mcp_tools():
    """Returns all dynamically registered MCP tools."""

    tools = []

    for tool_name in manager.tool_registry.list_tools():
        tool = manager.tool_registry.get_tool(tool_name)

        if tool and tool.get("type") == "mcp":
            tools.append({
                "name": tool_name,
                "server_name": tool.get("server_name"),
                "tool_name": tool.get("tool_name"),
                "description": tool.get("description", ""),
                "input_schema": tool.get("input_schema", {}),
                "idempotent": tool.get("idempotent", False),
                "available": manager.mcp_manager.is_server_available(
                    tool.get("server_name")
                ),
            })

    return {
        "tools": tools,
        "total": len(tools)
    }


@app.post("/mcp/tools/{tool_name}", dependencies=EXPENSIVE)
async def execute_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any]
):
    check_tool_arguments_size(arguments)

    tool = manager.tool_registry.get_tool(tool_name)

    if tool is None:
        raise HTTPException(
            status_code=404,
            detail=f"MCP tool '{tool_name}' not found."
        )

    if tool.get("type") != "mcp":
        raise HTTPException(
            status_code=400,
            detail=f"'{tool_name}' is not an MCP tool."
        )

    try:
        result = await manager.tool_execution_service.execute(
            tool_name=tool_name,
            arguments=arguments
        )
        return result

    except MCPArgumentValidationError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        ) from error

    except MCPCommunicationError as error:
        # Covers MCPToolExecutionError and lost or missing connections.
        raise HTTPException(
            status_code=502,
            detail=str(error)
        ) from error

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail="Internal server error."
        ) from error
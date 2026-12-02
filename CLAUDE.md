# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Agent Manager is a Python backend for building, running and coordinating AI agents. It is meant to be a generic, extensible agent core: other projects plug in as external services or MCP servers, not as hard-coded dependencies. `Agent_Manager_Resumen_Proyecto_Bitacora.md` (Spanish) is the project log. It records the roadmap, the current phase and the working rules. Read it before starting a new phase of work.

## Commands

Windows dev environment with a `.venv` (Python 3.14; the code supports 3.11+). `README.md` is the operator runbook (install, configure, run, health, logs, smoke test, audit, backup). `.env.example` lists every setting with its default, and `tests/test_deployment_kit.py` fails when a setting the code reads is missing from it or a default differs, so add new settings there. CI (`.github/workflows/tests.yml`) runs the unit tests on Linux for 3.11 and 3.14 on every push, with no real keys.

```bash
pip install -r requirements.txt
# Dev tools (pip-audit): pip install -r requirements-dev.txt; python -m pip_audit -r requirements.txt

# Run the API (VS Code launch config "Debug FastAPI" does the same on port 8000)
# Needs AGENT_API_KEY in .env; clients send it as the X-API-Key header
uvicorn api.server:app --reload

# Full test suite (unittest; pytest also works as a runner)
python -m unittest discover -s tests -v

# Single file / single test
python -m unittest tests.test_orchestrator -v
python -m unittest tests.test_orchestrator.TestOrchestrator.test_missing_agent -v
```

Test notes:
- `tests/test_smoke_real_api.py` runs the real API under uvicorn against real Gemini and the example MCP servers (temp data, its own API key). It is skipped unless `AGENT_SMOKE_REAL=1`. Run it before every merge (`AGENT_SMOKE_REAL=1 python -m unittest tests.test_smoke_real_api -v`): the unit tests mock the LLM client, and a Phase 6 bug that broke every real Gemini call passed all of them.
- `tests/test_planner_real_gemini.py` calls the real Gemini API and needs `GEMINI_API_KEY` (loaded from `.env`). Run it explicitly as a script.
- `tests/mcp_test_server.py` (stdio) and `tests/mcp_http_test_server.py` / `tests/mcp_http_server_fixture.py` (streamable HTTP, dynamic ports) are MCP test servers that the tests start themselves. They are not test cases.
- Tests must isolate their data in temp dirs. For example, build `MemoryManager(persistent=PersistentMemory(path=...), experience=ExperienceMemory(path=...))`, or `MemoryManager(data_dir=...)` (or subclass `MemoryTestCase` from `tests/memory_test_support.py`), `AIagent(..., memory_path=...)`, and `KnowledgeBase(folder=..., data_dir=...)` (or subclass `KnowledgeTestCase` from `tests/knowledge_test_support.py`). Defaults write to real files under `data/`, and tests must not modify those. Even opening Chroma rewrites its sqlite file, so `VectorStore` opens it lazily on first use.
- Logging: `core/logger.py` attaches no file handler at import. `configure_logging()` (called from the API lifespan and `main.py`) adds a rotating handler at `logs/agent.log`, or at `AGENT_LOG_FILE` when set. A test that enters the API lifespan (`with TestClient(app)`) must `import log_isolation` first, so it logs to a temp file and points `AGENT_DATA_DIR` (the data dir of the knowledge and memory stores) at a temp dir.
- `logs/` and `data/` are runtime state and are gitignored. Every loader starts empty when its file is missing.

## Architecture

**Composition root.** `core/composition.py::create_application()` builds a single shared object graph. It creates `MemoryManager`, `KnowledgeBase`, `ToolRegistry`, `MCPManager(tool_registry)` and `ToolExecutionService(registry, mcp_manager)`. It hands all of them to `Manager` and injects them into the four agents and the `Orchestrator`. Components must receive their dependencies through this root rather than creating their own instances. Many constructors still fall back to `X()` when passed `None`, for backward compatibility, and tests check dependency identity to catch duplicates. `api/server.py` calls `create_application()` at import time. Its lifespan connects the MCP servers listed in `config/mcp_servers.json` and closes them on shutdown.

**Workflow** (`core/orchestrator.py::Orchestrator.run(goal, agent, max_retries)`):
1. `ResearchAgent.research` (sync, uses the RAG `KnowledgeBase`) produces a `ResearchResult`.
2. `PlannerAgent.create_plan` (sync, Gemini) returns text. `parse_plan` turns it into a `Plan.from_legacy(...)`, and `validate_plan` checks it. An invalid plan is recorded as a failed attempt, and its validation feedback goes into the next `replan`.
3. `await ExecutorAgent.execute_plan(plan, agent)` (async) runs each step through `ToolExecutionService`.
4. `EvaluatorAgent.evaluate` (sync, Gemini) returns an `EvaluationResult`.
5. The loop stops on success, when `max_retries` is used up, or when an error has `retryable=False`. Otherwise it calls `planner.replan(...)` with the execution and evaluation feedback. The result is a `WorkflowResult`.

The planner's prompt pulls in past experiences through `memory/memory_context_builder.py`, so plans learn from previous runs.

Prompt hygiene: anything from a user, a document, a tool or memory goes into a prompt through `core/prompting.untrusted(label, text)`, and every prompt includes `UNTRUSTED_DATA_RULE`. The executor files each experience under the workflow goal (`execute_plan(..., goal=)`), stores only a 500-character excerpt of tool output, and records `source` (`local`/`mcp`). Results are kept local to each `execute_plan` call.

**Typed contracts** (`core/contracts.py`). These are Pydantic models with `extra="forbid"`: `Plan`/`PlanStep`, `ToolResult` (`source: "local" | "mcp"`), `ExecutionResult`, `EvaluationResult`, `WorkflowResult` and `ErrorInfo`. They deliberately support legacy dict-style access (`__getitem__`, `.get`, `from_legacy`, `to_legacy_dict`, `Plan == list`), so older callers, API routes and tests keep working. Keep that compatibility unless removing it is an explicit decision.

**API access control** (`api/security.py`). Every route except `/`, `/status` and `/system/health` carries `dependencies=PROTECTED`, which requires the `X-API-Key` header to match `AGENT_API_KEY`. If no key is configured, protected routes fail closed with 503. `TrustedHostMiddleware` only accepts Host headers listed in `AGENT_ALLOWED_HOSTS` (default `localhost,127.0.0.1`). Routes that call an LLM, embed text or run tools use `dependencies=EXPENSIVE`, which adds a per-client rate limit (`api/limits.py`). They take `goal`/`query` through `goal_param`/`query_param`, which cap the length. New routes must be protected; `tests/test_api_security.py` fails for any unprotected route. API tests build clients with `make_client(app)` from `tests/api_test_support.py`.

**Limits** (`core/limits.py`). Timeouts, input caps and the rate limit come from `AGENT_*` environment variables with defaults, read on each call. Gemini/Ollama clients get `AGENT_LLM_TIMEOUT_SECONDS`, and temporary provider failures (429, 5xx, timeouts; `api_client.is_transient_llm_error`) are retried with backoff up to `AGENT_LLM_MAX_ATTEMPTS` (default 3), after which the agent's error is marked `retryable`. Keep the Gemini client in a variable for the whole call: the SDK closes its connection when the client object is garbage-collected. MCP tool calls get `AGENT_MCP_TIMEOUT_SECONDS`, and MCP startup gets `AGENT_MCP_CONNECT_TIMEOUT_SECONDS`. The orchestrator runs the synchronous agents with `asyncio.to_thread`, so LLM calls never block the event loop. API tests run with the rate limit off (`AGENT_RATE_LIMIT_PER_MINUTE=0`). A whole workflow is bounded by `AGENT_WORKFLOW_TIMEOUT_SECONDS` (default 300; it then fails with non-retryable `workflow_timeout`, HTTP 504; an LLM call already in a worker thread finishes in the background). At most `AGENT_MAX_CONCURRENT_WORKFLOWS` (default 4) run at once; beyond that `Orchestrator.run` raises `WorkflowBusyError` (`workflow_busy`, HTTP 503 with `Retry-After`). `BodySizeLimitMiddleware` (`api/limits.py`) refuses request bodies over `AGENT_MAX_BODY_BYTES` (default 1 MB) with 413, including chunked bodies. For all three, 0 disables. Every numeric setting is listed in `NUMERIC_SETTINGS`; an invalid value falls back to its default, and `invalid_settings()` lists it so startup logs a warning and `/system/status` reports `degraded`. Add new numeric settings to that table.

**Errors** (`core/exceptions.py`). `AgentError` subclasses carry `code`, an `ErrorCategory`, `retryable` and `details`, and convert with `.to_error_info()`. The Orchestrator turns `AgentError`s into a failed `WorkflowResult`, and wraps unexpected exceptions as `InternalAgentError`/`PlanningError`. The API's exception handler maps categories to HTTP codes: validation/planning → 422, execution/tool/mcp/evaluation/research → 502, internal → 500 with a generic message.

**Tools.** `ToolRegistry` holds two kinds of entries:
- Local tools are `{"type": "local", "handler": fn}`, where the handler has the signature `handler(agent)` and mutates agent state such as `energy`/`status`. The `Manager` registers `work`, `rest`, `recharge` and `search_knowledge`. These names are also hard-coded as the allowed actions in the planner prompt.
- MCP tools are registered by `MCPManager` when it discovers a server's tools, under the name `"{server_name}.{tool_name}"`, and take `arguments` checked against their `input_schema`.

`ToolExecutionService.execute(tool_name, agent, arguments)` is the single dispatch point. Agents should not branch on tool type themselves.

**MCP** (`integrations/`). `MCPManager` manages one `MCPClient` per server. Each `MCPClient` connection is owned by its own background task (`_own_connection`), which opens the transport, holds the session and closes it. The MCP SDK reports a lost connection by cancelling the task that opened it, so never open a transport or session in the caller's task, and never catch only `Exception` around session calls: go through `MCPClient._request`. Each client has a `status` of `connected`, `down` (lost: `mcp_connection_lost` or `mcp_session_expired`, detected on call errors or by the owner task) or `disconnected`. Calls to a down server fail fast with `mcp_not_connected`, while timeouts and tool errors leave a server up. A lost server is reconnected in the background by `MCPManager._reconnect`, with exponential backoff (`AGENT_MCP_RECONNECT_*`, 0 attempts disables it). Status is `reconnecting` meanwhile, and the server's tools are registered again on success. `MCPManager.server_status()` feeds `/mcp/servers`, the per-tool `available` flag in `/mcp/tools`, and `/system/health`, which reports `degraded` when any server is down. MCP call errors use distinct codes (`mcp_timeout`, `mcp_connection_lost`, `mcp_session_expired`, `mcp_not_connected`, `mcp_tool_error`, `mcp_call_failed`). `ToolExecutionService.is_retryable` sets `retryable`: true only when the call never ran, or when the tool is listed in the server's `idempotent_tools`. A timed-out call keeps running on the server, so never retry one blindly. Starting a server has its own timeout, separate from tool calls: `AGENT_MCP_CONNECT_TIMEOUT_SECONDS` (default 60), or a server's `connect_timeout_seconds`. A failed connect reports `mcp_connect_timeout`, `mcp_connection_failed` or `mcp_initialization_failed`, returns after about 1 s, and finishes cleanup in the background. Per-server limits: at most `max_concurrent_calls` calls in flight (`AGENT_MCP_MAX_CONCURRENT_CALLS`, default 10; a call that can't get a slot fails with retryable `mcp_busy`), and results up to `max_result_bytes` (`AGENT_MCP_MAX_RESULT_BYTES`, default 5 MB; larger results fail with `mcp_result_too_large`). Reproduce failures with `tests/mcp_chaos_server.py` (`--startup-delay` imitates a slow server), which has tools that hang, crash, fail, return large outputs or write a file late. `MCPTransportFactory` picks `stdio` or `streamable-http` from the server's config. A server entry with no `transport` key falls back to the legacy stdio format (`command`/`args`/`cwd`). A stdio `command` that is a bare `python`/`python3` is replaced with `sys.executable`, so servers run in the API's venv; a path is kept as written. `MCPArgumentValidator` validates call arguments. The MCP integration must stay generic, with no server-specific code.

MCP trust policy: `config/mcp_servers.json` is empty by default. The test servers live in `config/mcp_servers.example.json`, which you select with `AGENT_MCP_CONFIG`. A configured server exposes only the tools named in `allowed_tools` (`["*"]` = all), so tools are denied by default. Code that calls `connect_server` directly, without `allowed_tools`, registers every tool. `required` (default `true`) keeps the old behaviour, where one failed server stops startup; `false` skips that server with a warning. Server names must match `[A-Za-z0-9_-]`, with no dots. Tools with invalid names, duplicate names or oversized/deeply nested schemas are skipped. `ToolRegistry.register_mcp` refuses duplicate names. Plain `http://` is only accepted for local hosts. `tools/mcp_client.py` is older code; the current path is `integrations/`.

**Knowledge / RAG** (`knowledge/`). `KnowledgeBase` chunks and indexes `knowledge/documents/*.txt` into a persistent Chroma store at `data/vector_db` (or `AGENT_DATA_DIR`), which is gitignored. The registry, history and events JSON files there track document hashes. The API lifespan runs `sync()` once in a worker thread at startup (`AGENT_RAG_SYNC_ON_STARTUP`, default on; tests turn it off through `log_isolation`). `POST /knowledge/sync` and `GET /knowledge/status` do the same on demand and report the state. Writers share a re-entrant lock.
- Sync never stops on one file: unreadable, non-UTF-8, oversized (`AGENT_RAG_MAX_DOCUMENT_BYTES`, default 1 MB) or symlinked files are reported in `skipped` and keep any previous index. The loader only reads plain names of files directly in the folder.
- `check_consistency` compares the registry with what Chroma actually holds. It reports missing or extra chunks, chunks from another file version, and orphans (chunks with no registry entry or no source), and sync repairs them. Indexing clears a source's old chunks first. A damaged registry, history or events file is quarantined (`.corrupt-<timestamp>`) and rebuilt by the next sync. History adds a version only when the hash changes, and events are capped at 1,000.
- Categories come from `config/knowledge_categories.json` (file name → category; unlisted files are `general`). A category change re-indexes the file.
- Prompts get knowledge through `retrieve()`/`get_context()`. They leave out chunks farther than `AGENT_RAG_MAX_DISTANCE` (default 1.6, Chroma's default L2 distance, chosen from measured distances; 0 disables), keep identical text once, and hold whole chunks only. `retrieve()` also returns the sources used (`file#chunk@hash`), which end up in `ResearchResult.sources`. Both accept `source`/`category` filters.
- `tests/test_retrieval_quality.py` runs the labelled questions in `tests/retrieval_eval_set.json` (via `knowledge/retrieval_eval.py`) and fails if hit@1, MRR or the cut-off's accept/reject rates fall below their floors. Rerun it after changing chunking, filtering or the documents.

**Memory** (`memory/`). There are four kinds of memory, each with its own file under `data/` (or `AGENT_DATA_DIR`):
- **Experience memory** (`ExperienceMemory`, `agent_experience_memory.json`) holds past steps and lessons, and is the only memory the workflow learns from. The executor records one entry per step, and the legacy `AIagent` path records once (`record_experience=False` on the executor), adding its reflection as `lesson`. `record()` validates entries: `action` and a bool `success` are required, unknown fields are refused, and result/error/lesson are cut to 500 characters. Each entry carries `source`, `agent` and `workflow_id`. The Orchestrator sets the workflow id per run through `core/workflow_context.py` and returns it on `WorkflowResult.workflow_id`. Retrieval ranks by keyword overlap, counts failures older than 30 days at half weight, breaks ties by recency and returns identical experiences once; `tests/test_experience_quality.py` measures it on `tests/experience_eval_set.json` (via `memory/retrieval_eval.py`) with floors. Entries are capped at 1,000, and `AGENT_MEMORY_MAX_AGE_DAYS` (default off) drops older ones on load.
- **Persistent memory** (`PersistentMemory`, `agent_persistent_memory.json`) holds key/value facts. Keys reach planner prompts only if they are listed in `config/memory.json` (`prompt_keys`, empty by default).
- **Agent memory**: each `AIagent` has its own long-term history in `agents/<name>.json` (`memory/agent_memory.py`). At API startup, the legacy shared `memory.json` is migrated once (`long_term` to the configured agent, other keys to persistent memory) and kept as `memory.json.migrated`.
- **Working memory** (`WorkingMemory`) is in RAM only and currently unused.

Memory is inspected and cleaned through protected routes: `GET`/`DELETE /memory/experiences` (filters; deleting needs at least one filter), `DELETE /memory/experiences/{id}` and `GET`/`PUT`/`DELETE /memory/persistent/{key}`. The stores change-and-save under a lock, so the API's thread pool can write safely. They are not safe across processes: the API holds an OS lock on `data/.agent_manager.lock` and warns when another process holds it, so run a single worker. Startup also logs files in `data/` that nothing uses, without deleting them.

**Observability.** All logging goes through `core/logger.py`.
- Each line reads `<UTC time> LEVEL agent.<module> [req=<id> wf=<id>] message`, and tracebacks are indented under their entry with `  | `. `AGENT_LOG_FORMAT=json` writes JSON lines instead.
- The formatters escape control characters and cut messages at 2,000 characters. Log user text through `excerpt()` (first 200 characters plus the length) and plans through `plan_summary()`, never whole.
- uvicorn's error logger writes to the same file.
- `api/observability.py` is the outermost middleware:
    - It gives each request an id (a safe client `X-Request-ID`, else a new one) and returns it in the response.
    - It logs each request once (method, path without the query string, status, duration).
    - It turns unexpected exceptions into a JSON 500 with an `error_id`; the traceback is logged under that id.
- The request id and the workflow id live in `core/workflow_context.py` context variables, and a logging filter stamps them on every record.
- `core/metrics.py` counts and times HTTP requests (by route template), workflows, tool calls and LLM calls. `api/api_client.py` logs each LLM call's model, duration and lengths, never the prompt.

Protected routes:
- `/system/status` checks every part and reports `degraded` with reasons.
- `/system/stats` returns the metrics.
- `/system/logs` returns the newest entries, filterable by `level`, `request_id`, `workflow_id` and `limit`, and reads the file from the end (`api/log_reader.py`).

Startup logs one `[API] Started:` summary line, with no secret values. The public `/system/health` and `/status` are unchanged.

**Persistence** (`core/storage.py`). JSON state files are written with `atomic_write_json`, which writes a temp file and then calls `os.replace`. A memory or knowledge file that can't be read is renamed to `<name>.corrupt-<timestamp>` (`load_json_or_quarantine`) and the store starts empty, so a damaged file never stops startup. On Windows, `os.replace` is retried briefly when another handle has the file open. Default paths are built with `project_path(...)` from the project root, never from the working directory.

**LLM providers** (`api/api_client.py`). The agents use `geminiAI` (google-genai, `GEMINI_API_KEY`). `ollamaAI`/`ollamaEmbed` exist, and the legacy `AIagent` can use them.

**`agents/agent.py::AIagent`** is the stateful agent: name, goal, energy, status and step loop. It also serves as the compatibility layer for historical behaviour and the `/agent/*` endpoints. The newer endpoints (`/research`, `/plan`, `/workflow/full`, `/mcp/*`) go through the composed agents and the orchestrator. Existing routes must stay backward compatible.

## Working rules (from the project log)

- Work in scoped phases with stated objectives, constraints and acceptance criteria. Don't widen scope, do broad refactors or start later phases without approval.
- Don't remove historical compatibility (legacy dict access, old config formats, old endpoints) without an explicit decision.
- Report test results with evidence. Don't assume tests pass.
- Treat external tools and MCP servers as untrusted by default. Autonomy is controlled, not unlimited.

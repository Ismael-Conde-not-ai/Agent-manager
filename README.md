# Agent Manager

A Python backend for building, running and coordinating AI agents. A workflow researches a goal from a local knowledge base, plans it with Gemini, runs the plan through local tools and MCP servers, and evaluates the result. It is served as an HTTP API (FastAPI).

This README is the operator's runbook: install, configure, run, check, back up. Architecture notes for developers are in `CLAUDE.md`.

## Requirements

- Python 3.11 or newer. It is developed and tested on 3.14 (see `.python-version`); CI tests 3.11 and 3.14.
- A Gemini API key. The free tier allows only a few requests per day for some models, and one workflow makes 3 to 5 LLM calls.
- Run one API process with one worker. Memory and knowledge files are not safe across processes; a second process on the same data folder logs a warning and makes `/system/status` report `degraded`.

## Install

```bash
git clone <repository-url> agent-manager
cd agent-manager
python -m venv .venv
# Windows:      .venv\Scripts\activate
# Linux/macOS:  source .venv/bin/activate
pip install -r requirements.txt
```

For operating tools (the dependency audit below), install `requirements-dev.txt` instead.

## Configure

```bash
cp .env.example .env
```

Fill in the two keys in `.env`:

- `GEMINI_API_KEY`: your Gemini key.
- `AGENT_API_KEY`: a long random value. Clients send it as the `X-API-Key` header. Without it, every protected route answers 503.

Every other setting in `.env.example` is commented out and shows its default. The ones you are most likely to change:

| Setting | Default | What it does |
| --- | --- | --- |
| `AGENT_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Host headers the API accepts. Add your host name when serving behind a proxy. |
| `AGENT_DATA_DIR` | `data/` | Where memory and the knowledge index live. |
| `AGENT_LOG_FILE` | `logs/agent.log` | Log file, rotated automatically. |
| `AGENT_MCP_CONFIG` | `config/mcp_servers.json` | The MCP servers to connect. |
| `AGENT_WORKFLOW_TIMEOUT_SECONDS` | `300` | Longest a workflow may run (then HTTP 504). |
| `AGENT_MAX_CONCURRENT_WORKFLOWS` | `4` | Workflows at once (more get HTTP 503). |
| `AGENT_RATE_LIMIT_PER_MINUTE` | `30` | Expensive requests per client per minute (then HTTP 429). |

An invalid value (a typo such as `1,6` or `abc`) is ignored and the default is used. The API logs a warning for it at startup, and `/system/status` reports `degraded` and names it.

### MCP servers

`config/mcp_servers.json` is empty, so no tool server is connected by default. Each server lists the tools it may expose in `allowed_tools`; anything else is denied. `config/mcp_servers.example.json` shows both transports (stdio and streamable HTTP) with the test servers; point `AGENT_MCP_CONFIG` at it to try them. A stdio `command` of plain `python` runs the same interpreter as the API, so the virtual environment is used.

### Knowledge

Put `.txt` documents (UTF-8, up to 1 MB each) in `knowledge/documents/`. They are indexed at startup and on `POST /knowledge/sync`. Categories come from `config/knowledge_categories.json`.

## Run

```bash
uvicorn api.server:app --host 127.0.0.1 --port 8000
```

Keep the default single worker; don't pass `--workers`. The first start downloads the embedding model used by the knowledge index (about 80 MB), so it needs internet access once.

To serve other machines, put the API behind a reverse proxy with TLS, and add the public host name to `AGENT_ALLOWED_HOSTS`. The API key is the only authentication.

## Check health

| Route | Key needed | Answers |
| --- | --- | --- |
| `GET /system/health` | no | `running`, or `degraded` when an MCP server is down. For load balancers. |
| `GET /system/status` | yes | Every part checked: MCP servers, knowledge sync, memory files, data folder lock, LLM, settings, workflows. `ok`, or `degraded` with a plain reason for each problem. |
| `GET /system/stats` | yes | Counts and durations of requests, workflows, LLM calls and tool calls. |

```bash
curl http://127.0.0.1:8000/system/health
curl -H "X-API-Key: $AGENT_API_KEY" http://127.0.0.1:8000/system/status
```

`/system/status` turns `degraded` when the last 5 LLM calls all failed, which usually means a wrong key or an exhausted quota; its reason quotes the last error.

## Read logs

Each line reads `<UTC time> LEVEL agent.<module> [req=<request id> wf=<workflow id>] message`. Every response carries its request id in the `X-Request-ID` header, and a workflow response carries `workflow_id`, so you can find all lines for one request or workflow:

```bash
curl -H "X-API-Key: $AGENT_API_KEY" \
  "http://127.0.0.1:8000/system/logs?workflow_id=<id>&limit=100"
```

`/system/logs` also filters by `level` and `request_id`. An unexpected error answers HTTP 500 with an `error_id`; search the log for it to find the traceback. Set `AGENT_LOG_FORMAT=json` for JSON lines.

## Test

```bash
python -m unittest discover -s tests -v
```

The unit tests replace Gemini with fakes, so they need no key and make no paid calls. CI runs them on every push.

Before every merge, also run the real smoke test. It starts the API on temporary folders and makes a few real Gemini calls (research, one workflow) and one MCP call:

```bash
# Linux/macOS (Git Bash on Windows works too)
AGENT_SMOKE_REAL=1 python -m unittest tests.test_smoke_real_api -v
# Windows PowerShell
$env:AGENT_SMOKE_REAL = "1"; python -m unittest tests.test_smoke_real_api -v
```

It uses about 6 Gemini requests, so check your quota first.

## Audit dependencies

```bash
pip install -r requirements-dev.txt
python -m pip_audit -r requirements.txt
```

Run it before a release and after changing `requirements.txt`. An advisory with no fixed version stays listed until the package publishes one.

## Back up and restore

All state is in the data folder (`data/`, or `AGENT_DATA_DIR`): experience and persistent memory, per-agent memory, and the knowledge index with its registries. Logs are in `logs/`.

1. Stop the API. The knowledge index is a database that is written while the API runs, so a copy taken while it runs may be inconsistent.
2. Copy the whole data folder.
3. Start the API again.

To restore, stop the API, replace the data folder with the copy, and start it. Startup sync checks the knowledge index against `knowledge/documents/` and repairs any difference.

A damaged memory or registry file never stops startup: it is renamed to `<name>.corrupt-<timestamp>`, the store starts empty, and `/system/status` lists the file. Inspect it, then delete it.

## Upgrade

1. Stop the API and back up the data folder.
2. Pull the new version and run `pip install -r requirements.txt`.
3. Start the API and check `/system/status`.

"""Smoke test against the real API and the real LLM provider.

Skipped unless AGENT_SMOKE_REAL=1. Run it by hand before every merge
(see README.md):

    AGENT_SMOKE_REAL=1 python -m unittest tests.test_smoke_real_api -v

It starts uvicorn on a free port with temp data and log folders, the real
GEMINI_API_KEY from .env and the example MCP servers, then runs research,
a full workflow and one MCP tool call. It makes about 5-8 Gemini calls.
A workflow may fail its evaluation (the built-in tools produce no
content); the test checks that every step ran and every LLM call
succeeded, not the evaluator's verdict.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENABLED = os.environ.get("AGENT_SMOKE_REAL") == "1"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(ENABLED, "set AGENT_SMOKE_REAL=1 to run against the real API and Gemini")
class TestRealApi(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        temp = Path(cls._temp.name)
        cls.port = free_port()
        cls.api_key = secrets.token_hex(16)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
        env.update({
            "AGENT_API_KEY": cls.api_key,
            "AGENT_DATA_DIR": str(temp / "data"),
            "AGENT_LOG_FILE": str(temp / "agent.log"),
            "AGENT_MCP_CONFIG": str(ROOT / "config" / "mcp_servers.example.json"),
            "AGENT_RAG_SYNC_ON_STARTUP": "1",
            "AGENT_RATE_LIMIT_PER_MINUTE": "0",
        })
        cls.log_file = temp / "agent.log"
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "api.server:app", "--port", str(cls.port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                status = cls.call("GET", "/system/status")[1]
                if status["checks"]["knowledge"]["last_sync"]:
                    return
            except (OSError, KeyError, TypeError):
                pass
            time.sleep(0.5)
        cls.tearDownClass()
        raise RuntimeError("the API did not start and sync within 120 s")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(30)
        cls._temp.cleanup()

    @classmethod
    def call(cls, method, path, params=None, body=None, timeout=300):
        url = f"http://127.0.0.1:{cls.port}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Host": "localhost", "X-API-Key": cls.api_key,
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.fp.read() or b"null")

    def llm_counts(self):
        """(attempt outcomes, retries by error type) from /system/stats."""
        stats = self.call("GET", "/system/stats")[1]["metrics"]
        outcomes = {e["labels"]["outcome"]: e["count"] for e in stats.get("llm_calls", [])}
        retries = {e["labels"]["error"]: e["count"] for e in stats.get("llm_retries", [])}
        return outcomes, retries

    def test_1_startup(self):
        status = self.call("GET", "/system/status")[1]
        self.assertTrue(status["checks"]["knowledge"]["last_sync"]["success"])
        self.assertTrue(status["checks"]["llm"]["api_key_configured"])
        self.assertIn("local_test_server",
                      [s["name"] for s in status["checks"]["mcp"]["servers"] if s["status"] == "connected"])

    def test_2_research(self):
        code, body = self.call("POST", "/research", {"query": "How do AI agents use planning?"})

        self.assertEqual(code, 200, body)
        self.assertTrue(body["result"].strip())
        self.assertTrue(body["sources"])

    def test_3_workflow(self):
        self.assertEqual(self.call("POST", "/agent/create")[0], 200)

        code, body = self.call(
            "POST", "/workflow/full",
            {"goal": "Prepare a short factual summary of how AI agents use planning."},
        )

        self.assertIn(code, (200, 502), body)
        self.assertTrue(body["workflow_id"], body)
        self.assertGreaterEqual(len(body["attempts"]), 1, body)
        for attempt in body["attempts"]:
            self.assertIsNotNone(attempt["plan"], attempt)
            self.assertIsNotNone(attempt["evaluation"], attempt)

    def test_4_mcp_tool(self):
        code, body = self.call("POST", "/mcp/tools/local_test_server.add_numbers", body={"a": 2, "b": 3})

        self.assertEqual((code, body["result"]), (200, "5"), body)

    def test_5_every_llm_call_succeeded(self):
        # llm_calls counts every attempt; an attempt that failed with a
        # temporary error and was retried also appears in llm_retries.
        # Every failed attempt must have been retried (none was final).
        outcomes, retries = self.llm_counts()
        failed = {o.removeprefix("error:"): n for o, n in outcomes.items() if o != "ok"}

        self.assertGreaterEqual(outcomes.get("ok", 0), 3, outcomes)
        self.assertEqual(failed, retries, f"attempts {outcomes}, retries {retries}")


if __name__ == "__main__":
    unittest.main()

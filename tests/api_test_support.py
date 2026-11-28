"""Shared setup for tests that call the HTTP API.

Importing this module isolates the log file and configures a known API key,
so it must be imported before the app is used.
"""

import os

import log_isolation  # noqa: F401
from fastapi.testclient import TestClient

TEST_API_KEY = "test-api-key"
os.environ["AGENT_API_KEY"] = TEST_API_KEY
# Rate limiting is off by default in tests; tests of it enable it explicitly.
os.environ["AGENT_RATE_LIMIT_PER_MINUTE"] = "0"
AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}


def make_client(app, **kwargs):
    """A TestClient on an allowed host that sends the test API key."""
    kwargs.setdefault("base_url", "http://localhost")
    kwargs.setdefault("headers", AUTH_HEADERS)
    return TestClient(app, **kwargs)

"""API access control: API key authentication and allowed Host headers.

Configuration (environment or .env):
    AGENT_API_KEY        Required key for every protected route. When it is
                         not set, protected routes fail closed with 503.
    AGENT_ALLOWED_HOSTS  Comma-separated Host header values the API accepts.
                         Defaults to local addresses only.

A required custom header also blocks cross-site requests from browsers:
a page on another origin cannot add X-API-Key without a CORS preflight,
and this API grants no cross-origin access.
"""

import os
import secrets

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

API_KEY_HEADER_NAME = "X-API-Key"
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1")

_api_key_header = APIKeyHeader(
    name=API_KEY_HEADER_NAME,
    auto_error=False,
    description="API key configured with AGENT_API_KEY.",
)


def get_allowed_hosts() -> list[str]:
    configured = os.environ.get("AGENT_ALLOWED_HOSTS", "")
    hosts = [host.strip() for host in configured.split(",") if host.strip()]
    return hosts or list(DEFAULT_ALLOWED_HOSTS)


def require_api_key(
    provided_key: str | None = Security(_api_key_header),
) -> None:
    expected_key = os.environ.get("AGENT_API_KEY")

    if not expected_key:
        raise HTTPException(
            status_code=503,
            detail="API key is not configured on the server.",
        )

    if provided_key is None or not secrets.compare_digest(
        provided_key.encode("utf-8"),
        expected_key.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing API key.",
            headers={"WWW-Authenticate": API_KEY_HEADER_NAME},
        )

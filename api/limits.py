"""Request limits for the HTTP API: rate limiting and input sizes."""

import json
import threading
import time
from collections import defaultdict, deque
from typing import Annotated, Any

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse

from core.limits import (
    max_body_bytes,
    max_input_chars,
    max_tool_argument_bytes,
    rate_limit_per_minute,
)

WINDOW_SECONDS = 60.0


class SlidingWindowRateLimiter:
    """In-memory, per-client limit on requests in a rolling window."""

    def __init__(self, window_seconds=WINDOW_SECONDS, clock=time.monotonic):
        self.window_seconds = window_seconds
        self.clock = clock
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, client_id: str, limit: int) -> float | None:
        """Record a hit. Returns None if allowed, else seconds to wait."""
        if limit <= 0:
            return None

        now = self.clock()
        with self._lock:
            hits = self._hits[client_id]
            while hits and now - hits[0] >= self.window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                return max(self.window_seconds - (now - hits[0]), 0.0)
            hits.append(now)
            return None

    def reset(self):
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def rate_limit(request: Request) -> None:
    client_id = request.client.host if request.client else "unknown"
    retry_after = rate_limiter.check(client_id, rate_limit_per_minute())
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
            headers={"Retry-After": str(max(int(retry_after), 1))},
        )


def _check_text(value: str, name: str) -> str:
    if not value.strip():
        raise HTTPException(status_code=422, detail=f"'{name}' must not be empty.")
    limit = max_input_chars()
    if len(value) > limit:
        raise HTTPException(
            status_code=422,
            detail=f"'{name}' must be at most {limit} characters.",
        )
    return value


def goal_param(goal: Annotated[str, Query()]) -> str:
    return _check_text(goal, "goal")


def query_param(query: Annotated[str, Query()]) -> str:
    return _check_text(query, "query")


def check_tool_arguments_size(arguments: dict[str, Any]) -> None:
    size = len(json.dumps(arguments, default=str).encode("utf-8"))
    limit = max_tool_argument_bytes()
    if size > limit:
        raise HTTPException(
            status_code=413,
            detail=f"Tool arguments must be at most {limit} bytes.",
        )


class BodyTooLarge(HTTPException):
    def __init__(self, limit: int):
        super().__init__(
            status_code=413,
            detail=f"Request body must be at most {limit} bytes.",
        )


class BodySizeLimitMiddleware:
    """Refuse request bodies over AGENT_MAX_BODY_BYTES with 413.

    A declared Content-Length over the limit is refused before the body is
    read. A body without one (chunked) is counted as it arrives; the read
    that crosses the limit raises BodyTooLarge, which FastAPI turns into
    the 413 response.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        limit = max_body_bytes() if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return

        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await _reject(scope, receive, send, limit)
            return

        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge(limit)
            return message

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except BodyTooLarge:
            # Raised outside a FastAPI route (which would have answered it).
            if started:
                raise
            await _reject(scope, receive, send, limit)


def _content_length(scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _reject(scope, receive, send, limit):
    response = JSONResponse(
        status_code=413,
        content={"detail": f"Request body must be at most {limit} bytes."},
        headers={"Connection": "close"},
    )
    await response(scope, receive, send)

"""Request ids, request logging and the last-resort error handler.

Each request gets an id: the client's X-Request-ID when it is a safe
token, otherwise a new one. It is returned in the X-Request-ID response
header and stamped on every log line written while the request runs.

Every request is logged once, after it finishes, with method, path (never
the query string, which can carry goals), status and duration. An
exception no other handler took becomes a JSON 500 with an error_id; the
traceback is logged under that id, so the client never sees internals
but can quote the id.
"""

import logging
import re
import time
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

from core.metrics import metrics
from core.workflow_context import request_scope

http_logger = logging.getLogger("agent.http")
REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def request_id_for(request: Request) -> str:
    """The client's request id if it is a safe token, else a new one."""
    given = request.headers.get(REQUEST_ID_HEADER, "")
    if _SAFE_REQUEST_ID.fullmatch(given):
        return given
    return uuid4().hex[:16]


def internal_error_response(error_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "category": "internal",
                "message": "Internal server error.",
                "error_id": error_id,
            }
        },
    )


async def observe_requests(request: Request, call_next):
    start = time.perf_counter()
    with request_scope(request_id_for(request)) as request_id:
        try:
            response = await call_next(request)
        except Exception as error:  # noqa: BLE001 - last resort, logged in full
            error_id = uuid4().hex[:12]
            http_logger.error(
                "Unexpected error %s on %s %s",
                error_id, request.method, request.url.path,
                exc_info=error,
            )
            response = internal_error_response(error_id)
        duration_ms = (time.perf_counter() - start) * 1000
        route = request.scope.get("route")
        metrics.observe(
            "http_requests",
            duration_ms,
            method=request.method,
            route=getattr(route, "path", "unmatched"),
            status=response.status_code,
        )
        http_logger.info(
            "%s %s %d %.0fms",
            request.method, request.url.path, response.status_code, duration_ms,
        )
        response.headers[REQUEST_ID_HEADER] = request_id
    return response

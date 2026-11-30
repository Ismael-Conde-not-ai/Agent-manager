"""Request logging and the last-resort error handler.

Every request is logged once, after it finishes, with method, path (never
the query string, which can carry goals), status and duration. An
exception no other handler took becomes a JSON 500 with an error_id; the
traceback is logged under that id, so the client never sees internals
but can quote the id.
"""

import logging
import time
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

http_logger = logging.getLogger("agent.http")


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
    http_logger.info(
        "%s %s %d %.0fms",
        request.method, request.url.path, response.status_code, duration_ms,
    )
    return response

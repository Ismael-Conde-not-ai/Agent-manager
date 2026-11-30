"""The ids of the request and workflow currently running.

The API middleware sets the request id for the length of a request, and
the Orchestrator sets the workflow id for the length of a run. Code deeper
in the call (log lines, the executor recording experiences) reads them
without them being passed through every signature. Context variables
follow asyncio tasks and asyncio.to_thread, so concurrent requests and
workflows never see each other's ids.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_workflow_id: ContextVar[str | None] = ContextVar("workflow_id", default=None)
_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def current_request_id() -> str | None:
    """The current API request's id, or None outside a request."""
    return _request_id.get()


@contextmanager
def request_scope(request_id: str):
    token = _request_id.set(request_id)
    try:
        yield request_id
    finally:
        _request_id.reset(token)


def current_workflow_id() -> str | None:
    """The running workflow's id, or None outside a workflow."""
    return _workflow_id.get()


@contextmanager
def workflow_scope(workflow_id: str):
    token = _workflow_id.set(workflow_id)
    try:
        yield workflow_id
    finally:
        _workflow_id.reset(token)

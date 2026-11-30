"""The id of the workflow currently running, for tracing what it records.

The Orchestrator sets it for the length of a run; code deeper in the call
(the executor recording experiences) reads it without it being passed
through every signature. Context variables follow asyncio tasks and
asyncio.to_thread, so concurrent workflows never see each other's id.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_workflow_id: ContextVar[str | None] = ContextVar("workflow_id", default=None)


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

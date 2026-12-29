"""Event emission. Nodes and the router call `emit(...)`; inside a LangGraph run the
events go to the `custom` stream (picked up by the API and sent over SSE). Outside
a graph (unit tests of the router) they go to an optional fallback sink, or nowhere."""

from __future__ import annotations

import time
from contextvars import ContextVar
from typing import Any

from langgraph.config import get_stream_writer

_fallback_sink: ContextVar[list | None] = ContextVar("_fallback_sink", default=None)


def emit(type_: str, **data: Any) -> dict:
    event = {"type": type_, "ts": time.time(), **data}
    try:
        writer = get_stream_writer()
    except Exception:  # not inside a graph run
        writer = None
    if writer is not None:
        try:
            writer(event)
            return event
        except Exception:
            pass
    sink = _fallback_sink.get()
    if sink is not None:
        sink.append(event)
    return event


def capture_events() -> list:
    """Collect events emitted outside a graph (handy in tests)."""
    sink: list = []
    _fallback_sink.set(sink)
    return sink

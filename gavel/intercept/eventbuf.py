"""Per-call event buffers for concurrent read batches (owner decision 3, M3b Task 3).

In an all-read batch the calls run concurrently, so the events a call writes after its transport I/O would
land in completion order, which a replay (whose transport answers at once) cannot reproduce. Each call of such
a batch runs under its own CallBuffer (run_buffered). The call's tool.dispatched is written at once and synced,
then arms the buffer; every later event of that call is queued, and tool_batch flushes the buffers in model
order. Events before a call's tool.dispatched are never queued: nothing before the send awaits real I/O in a
read batch, so they are already in model order.
"""

from __future__ import annotations

from collections.abc import Awaitable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CallBuffer:
    armed: bool = False
    # (kind, payload, the EventLog.append keywords): queued in the order the call wrote them.
    pending: list[tuple[str, dict, dict]] = field(default_factory=list)


_CURRENT: ContextVar[CallBuffer | None] = ContextVar("gavel_call_buffer", default=None)


def current() -> CallBuffer | None:
    """The buffer of the call running in this context, if it runs in a concurrent read batch."""
    return _CURRENT.get()


async def run_buffered[T](coro: Awaitable[T], buf: CallBuffer | None = None) -> tuple[T, CallBuffer]:
    """Run coro with a fresh buffer (or `buf`, so a caller keeps it even if coro raises) set in its context.
    The tasks coro starts copy the context, so they write to the same buffer."""
    buf = buf if buf is not None else CallBuffer()
    token = _CURRENT.set(buf)
    try:
        out: Any = await coro
    finally:
        _CURRENT.reset(token)
    return out, buf

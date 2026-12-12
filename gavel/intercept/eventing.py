"""Event append and observer notification (design 4.5): a mixin of Pipeline.

In a concurrent read batch every write goes through the call's CallBuffer (eventbuf.py, owner decision 3): a
call's tool.dispatched is written at once and synced, and arms the buffer; the call's later events are queued
and flush() writes them in model order.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.intercept import eventbuf
from gavel.intercept.contract import ACTOR, InterceptContext, Interceptor, Kind
from gavel.intercept.gates import _outer_cancelled, _timeout

if TYPE_CHECKING:
    from gavel.core.events import Event


class EventingMixin:
    # Provided by Pipeline.
    interceptors: tuple[Interceptor, ...]
    log: Any
    principal: Any
    _event_mode: str

    @property
    def observers(self) -> list[Interceptor]:
        return [i for i in self.interceptors if i.kind == Kind.OBSERVER and i.mode != "off"]

    async def append(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        ctx: InterceptContext | None = None,
        step_id: str | None = None,
        parent_seq: int | None = None,
        approval_id: str | None = None,
        blobs: dict[str, str] | None = None,
    ) -> Event | None:
        """Append a harness event (actor ACTOR, on behalf of the principal, in this run's mode), then notify
        observers. step_id defaults to ctx's. None when the event was queued in an armed CallBuffer."""
        if step_id is None and ctx is not None:
            step_id = ctx.step_id
        return await self._write(
            kind, payload, ACTOR, step_id=step_id, parent_seq=parent_seq, approval_id=approval_id, blobs=blobs
        )

    async def _append_as(
        self, kind: str, payload: dict[str, Any], *, actor: str | None = None, notify: bool = True, **kw: Any
    ) -> Event | None:
        """The Dispatcher's writer. actor None is the harness (ACTOR); otherwise only a server actor (a harness
        read's tool.result, actor server:<name>). notify=False writes without notifying observers: the Dispatcher
        notifies them of its tool.dispatched itself, once the send has started."""
        if actor is None:
            actor = ACTOR
        elif not actor.startswith("server:"):
            raise ValueError(f"_append_as is for server actors only, not {actor!r}")
        return await self._write(kind, payload, actor, notify=notify, **kw)

    async def _write(
        self, kind: str, payload: dict[str, Any], actor: str, *, notify: bool = True, **kw: Any
    ) -> Event | None:
        """on_behalf_of and mode are always the principal's and this run's: no caller overrides them."""
        if overrides := sorted(kw.keys() & {"actor", "on_behalf_of", "mode"}):
            raise TypeError(f"_write got overriding keywords {overrides}")
        kw = {"actor": actor, "on_behalf_of": self.principal.user, "mode": self._event_mode, **kw}
        buf = eventbuf.current()
        if kind == kinds.TOOL_DISPATCHED:
            event = self.log.append(kind, payload, **kw)
            self.log.sync()  # durable before the call leaves the process (3.2)
            if buf is not None:
                buf.armed = True  # every later event of this call is queued
        elif buf is not None and buf.armed:
            buf.pending.append((kind, payload, kw))
            return None
        else:
            event = self.log.append(kind, payload, **kw)
        if notify:
            await self.emit(event)
        return event

    async def flush(self, buffers: Sequence[eventbuf.CallBuffer]) -> None:
        """Append the queued events buffer by buffer, in the order given (model order), and notify observers.
        Each buffer is disarmed first, so anything its call still writes goes straight to the log."""
        for buf in buffers:
            buf.armed = False
            pending, buf.pending = buf.pending, []
            for kind, payload, kw in pending:
                event = self.log.append(kind, payload, **kw)
                if kind != kinds.OBSERVER_FAILED:  # never notified (as emit writes it)
                    await self.emit(event)

    async def emit(self, event: Event) -> None:
        obs = self.observers
        if not obs:
            return

        async def one(o: Interceptor) -> None:
            try:
                await asyncio.wait_for(o.on_event(event), _timeout(o))  # type: ignore[attr-defined]
            except (Exception, asyncio.CancelledError) as exc:
                if isinstance(exc, asyncio.CancelledError) and _outer_cancelled():
                    raise
                self._observer_failed(o, exc)

        await asyncio.gather(*(one(o) for o in obs))

    def _observer_failed(self, o: Interceptor, exc: BaseException) -> None:
        payload = {"interceptor": f"{o.id}@{o.version}", "error": f"{type(exc).__name__}: {exc}"}
        kw = {"actor": ACTOR, "on_behalf_of": self.principal.user, "mode": self._event_mode}
        buf = eventbuf.current()
        if buf is not None and buf.armed:  # written after the call's I/O: in model order, at the flush
            buf.pending.append((kinds.OBSERVER_FAILED, payload, kw))
        else:
            self.log.append(kinds.OBSERVER_FAILED, payload, **kw)

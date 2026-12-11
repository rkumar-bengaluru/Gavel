"""Event append and observer notification (design 4.5): a mixin of Pipeline."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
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
    ) -> Event:
        """Append a harness event (actor ACTOR, on behalf of the principal, in this run's mode), then notify
        observers. step_id defaults to ctx's."""
        if step_id is None and ctx is not None:
            step_id = ctx.step_id
        return await self._write(
            kind, payload, ACTOR, step_id=step_id, parent_seq=parent_seq, approval_id=approval_id, blobs=blobs
        )

    async def _append_as(self, kind: str, payload: dict[str, Any], *, actor: str, **kw: Any) -> Event:
        """Server-actor events only (a harness read's tool.result, actor server:<name>); every other event is
        append()'s, as the harness."""
        if not actor.startswith("server:"):
            raise ValueError(f"_append_as is for server actors only, not {actor!r}")
        return await self._write(kind, payload, actor, **kw)

    async def _write(self, kind: str, payload: dict[str, Any], actor: str, **kw: Any) -> Event:
        """on_behalf_of and mode are always the principal's and this run's: no caller overrides them."""
        event = self.log.append(
            kind, payload, actor=actor, on_behalf_of=self.principal.user, mode=self._event_mode, **kw
        )
        await self.emit(event)
        return event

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
                self.log.append(
                    kinds.OBSERVER_FAILED,
                    {"interceptor": f"{o.id}@{o.version}", "error": f"{type(exc).__name__}: {exc}"},
                    actor=ACTOR,
                    on_behalf_of=self.principal.user,
                    mode=self._event_mode,
                )

        await asyncio.gather(*(one(o) for o in obs))

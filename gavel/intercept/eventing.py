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
        **kw: Any,
    ) -> Event:
        """Append to the log, then notify observers."""
        if ctx is not None:
            kw.setdefault("step_id", ctx.step_id)
        kw.setdefault("actor", ACTOR)
        kw.setdefault("on_behalf_of", self.principal.user)
        kw.setdefault("mode", self._event_mode)
        event = self.log.append(kind, payload, **kw)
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

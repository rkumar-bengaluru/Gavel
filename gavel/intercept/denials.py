"""The contexts and denials the harness itself makes (design 4.8), a mixin of Pipeline moved verbatim out of
batch.py (M4b-1 D1). Like the other mixins it holds no dispatcher and no ticket key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.intercept.contract import ACTOR, Hook, InterceptContext

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from gavel.intercept.history import HistoryView


class DenyMixin:
    # Provided by Pipeline.
    log: Any
    principal: Any
    run_mode: str
    _history: HistoryView
    append: Callable[..., Awaitable[Any]]

    def _ctx(self, hook: Hook, step_id: str | None, *, attrs: dict | None = None, **kw: Any) -> InterceptContext:
        return InterceptContext(
            hook=hook,
            run_id=self.log.run_id,
            step_id=step_id,
            seq=len(self.log.events),
            mode="replay" if self.run_mode == "replay" else "live",  # a bench (--fault) run mutates WinSim live
            principal=self.principal,
            actor=ACTOR,
            on_behalf_of=self.principal.user,
            history=self._history,
            attrs={"run_mode": self.run_mode, **(attrs or {})},
            **kw,
        )

    def _tool_ctx(self, step_id: str | None) -> InterceptContext:
        return self._ctx(Hook.PRE_TOOL_CALL, step_id)

    async def _append_deny(
        self, interceptor: str, reason: str, args_hash: str | None, ctx: InterceptContext, tool: str | None,
        call_id: str | None, hook: Hook = Hook.PRE_TOOL_CALL,
    ) -> None:
        """decision.made for a Deny the harness itself makes (not a configured interceptor); a post-execution one
        (escalate_after) is logged under post_tool_call."""
        await self.append(
            kinds.DECISION_MADE,
            {
                "interceptor": interceptor,
                "hook": hook.value,
                "verdict": "Deny",
                "reason": reason,
                "latency_ms": 0,
                "mode": "enforce",
                "effective": "Deny",
                "args_hash": args_hash,
                "tool": tool,
                "call_id": call_id,
            },
            ctx=ctx,
        )

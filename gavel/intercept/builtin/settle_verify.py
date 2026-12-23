"""SettleVerifyWrap: settle then verify every dispatched mutating call inside its own wrap chain (design 6.5).

Verification closes the call's ledger entry before the batch moves on, so a later sibling on the same resource
(services_stop X verified, then services_start X) is not refused by the executor's backstop. Nothing dispatched,
or an entry WAM cancelled or expired (nothing executed), is not_executed with no finding: no response, rollback or
receipt follows. An exception out of verify is the wrap's own failure: the pipeline records the call as ran with an
unknown outcome (the post-dispatch WrapFailed path) and the entry is abandoned to unknown, never verified.

In shadow it observes only: the verify's probes and settle events are logged, the ledger entry is not closed, and
the pipeline returns the inner outcome (no finding: the call's response is None and its entry stays open).
A risk: read call is passed straight through and logs nothing (applies_to). A dispatched mutating call whose manifest
has no settle spec gets no finding and its entry stays open; in enforce its response is planned as unknown (6.7),
except on a writable target (M3 C): a returned call there closes verified by its class, response allow.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from gavel.change.response import plan_response
from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Hook, InterceptContext, Kind, Mode, ToolOutcome

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor

NOT_EXECUTED_STATES = ("cancelled", "expired")


class SettleVerifyWrap:
    id = "settle_verify"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 40
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, executor: ChangeExecutor, *, mode: Mode = "enforce") -> None:
        self.executor = executor
        self.mode: Mode = mode

    def applies_to(self, ctx: InterceptContext) -> bool:
        return ctx.tool is not None and ctx.tool.manifest.risk != "read"

    async def around(
        self, ctx: InterceptContext, call_next: Callable[[InterceptContext], Awaitable[ToolOutcome]]
    ) -> ToolOutcome:
        call = ctx.tool
        if call is None or call.manifest.risk == "read":
            return await call_next(ctx)
        out = await call_next(ctx)
        d = self.executor.dispatched_for(ctx.step_id, call.id)
        if d is None or d.ledger_state in NOT_EXECUTED_STATES:
            return dataclasses.replace(out, status="not_executed")
        shadow = ctx.attrs.get("interceptor_mode") == "shadow"
        m = call.manifest
        if m.settle is None:
            if not shadow and d.transport.outcome == "returned" and await self.executor.close_by_class(
                    call, d, step_id=ctx.step_id):  # M3 C: a writable target's write closes by its class
                return dataclasses.replace(out, status="verified", response="allow")
            # No settle spec: no finding, and the entry stays open. In enforce the call's outcome is unknown, so 6.7
            # applies as for any unknown (a destructive or irreversible call escalates); shadow leaves it None.
            return out if shadow else dataclasses.replace(
                out, response=plan_response(m.risk, m.reversibility, "unknown", "exact"))
        # Without a snapshot (a shadowed SnapshotWrap) verify checks the expected effects only, skips collateral,
        # and the finding has rollback_available False.
        finding = await self.executor.verify(call, d, d.snapshot, step_id=ctx.step_id, shadow=shadow)
        return dataclasses.replace(out, status=finding.outcome, finding=finding)

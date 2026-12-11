"""SettleVerifyWrap: settle then verify every dispatched mutating call inside its own wrap chain (design 6.5).

Verification closes the call's ledger entry before the batch moves on, so a later sibling on the same resource
(services_stop X verified, then services_start X) is not refused by the executor's backstop. Nothing dispatched,
or an entry WAM cancelled or expired (nothing executed), is not_executed with no finding: no response, rollback or
receipt follows. An exception out of verify is the wrap's own failure: the pipeline records the call as ran with an
unknown outcome (the post-dispatch WrapFailed path) and the entry is abandoned to unknown, never verified.

In shadow it observes only: the verify's probes and settle events are logged, the ledger entry is not closed, and
the pipeline returns the inner outcome (no finding: the call's response is None and its entry stays open).
A risk: read call is passed straight through and logs nothing (applies_to); a mutating call whose manifest has no
settle spec is passed through with no finding (its entry stays open, fail closed).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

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
        if call is None or call.manifest.risk == "read" or call.manifest.settle is None:
            # No settle spec: the manifest declares no verification, so there is no finding and the call's ledger
            # entry stays open (LedgerGate blocks a "done" claim; the final report lists it as unknown).
            return await call_next(ctx)
        out = await call_next(ctx)
        d = self.executor.dispatched_for(ctx.step_id, call.id)
        if d is None or d.ledger_state in NOT_EXECUTED_STATES:
            return dataclasses.replace(out, status="not_executed")
        shadow = ctx.attrs.get("interceptor_mode") == "shadow"
        # Without a snapshot (a shadowed SnapshotWrap) verify checks the expected effects only, skips collateral,
        # and the finding has rollback_available False.
        finding = await self.executor.verify(call, d, d.snapshot, step_id=ctx.step_id, shadow=shadow)
        return dataclasses.replace(out, status=finding.outcome, finding=finding)

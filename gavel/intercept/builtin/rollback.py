"""RollbackWrap: the design 6.7 response for a verified call's finding, the rollback and the receipt (6.6).

It sits between SnapshotWrap (20) and SettleVerifyWrap (40), so its call_next returns the finding. The response is
computed here and only here (the batch uses outcome.response); a rollback_* response runs the executor's rollback
(its own restore verification decides after_rollback), and any response but allow writes a receipt the model sees
as a new user turn. No finding (nothing dispatched, a shadowed SettleVerify, a manifest without settle) means no
response of its own and no receipt: the inner outcome is returned as it is, with SettleVerify's response if any.

A rollback that raises is a rollback that was not verified: halt_escalate (fail closed), never the post-dispatch
unknown path, whose 6.7 response would let a half-restored write go on. Likewise a receipt that cannot be written
never weakens the planned response: a non-escalating one becomes halt_escalate. Once a finding exists, nothing in
this wrap raises but a shadow refusal or a replay divergence. In shadow it observes only: a rollback is
refused by the executor before any I/O (host_error:ShadowWrite), and no receipt is written.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from gavel.change.response import ESCALATING, after_rollback, response_for
from gavel.change.types import RollbackResult, ShadowWrite
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    ReplayDivergence,
    ToolOutcome,
)

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor
    from gavel.intercept.contract import ToolCall


class RollbackWrap:
    id = "rollback"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 30
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, executor: ChangeExecutor, *, mode: Mode = "enforce") -> None:
        self.executor = executor
        self.mode: Mode = mode

    async def _record(self, call: ToolCall, stage: str, exc: Exception, step_id: str | None) -> None:
        """Best effort: a failure this wrap absorbed is recorded; a record that fails never undoes the escalation."""
        with contextlib.suppress(Exception):
            await self.executor.record_failure(call, stage, exc, step_id=step_id)

    def applies_to(self, ctx: InterceptContext) -> bool:
        return ctx.tool is not None and ctx.tool.manifest.risk != "read"

    async def around(
        self, ctx: InterceptContext, call_next: Callable[[InterceptContext], Awaitable[ToolOutcome]]
    ) -> ToolOutcome:
        call = ctx.tool
        if call is None or call.manifest.risk == "read":
            return await call_next(ctx)
        out = await call_next(ctx)
        finding = out.finding
        if finding is None:
            return out
        shadow = ctx.attrs.get("interceptor_mode") == "shadow"
        m = call.manifest
        response = response_for(m.risk, m.reversibility, finding)
        rb: RollbackResult | None = None
        acted = False  # the rollback returned: it ran its actions (verified or not)
        if response.startswith("rollback_"):
            d = self.executor.dispatched_for(ctx.step_id, call.id)
            try:
                rb = await self.executor.rollback(call, finding, d.snapshot if d is not None else None,
                                                  step_id=ctx.step_id, shadow=shadow)
                acted = True
            except (ShadowWrite, ReplayDivergence):
                raise  # shadow: logged as host_error, nothing written; replay could not follow: no failed rollback
            except Exception as exc:  # noqa: BLE001 - a rollback that failed is not verified: halt and escalate (6.7)
                # Recorded (before rollback.started too: a failed read of the current state leaves no other trace).
                await self._record(call, "rollback", exc, ctx.step_id)
                rb = RollbackResult(actions=(), verified=False, finding=None)
            response = after_rollback(response, rb.verified)
        if shadow:
            return out  # observe only: no receipt reaches the model
        receipt = None
        if response != "allow":
            try:
                receipt = (await self.executor.receipt(call, finding, rb, step_id=ctx.step_id)).to_json()
            except Exception as exc:  # noqa: BLE001 - never a weaker response than the planned one (fail closed)
                # The model would not be told, and the post-dispatch unknown path could plan a non-escalating
                # response over a half-restored state: escalate instead, whatever was planned.
                response = response if response in ESCALATING else "halt_escalate"
                out = dataclasses.replace(out, error=f"receipt_failed:{type(exc).__name__}")
                await self._record(call, "receipt", exc, ctx.step_id)
        # rolled_back means the rollback completed (returned), verified or not. A rollback that raised part-way is
        # rolled_back False, while its receipt says "rollback attempted; rollback NOT verified": some actions may
        # have run, and the halt_escalate response hands the half-restored state to the human.
        return dataclasses.replace(
            out, rolled_back=acted, rollback_verified=rb.verified if rb is not None else None,
            response=response, receipt=receipt,
        )

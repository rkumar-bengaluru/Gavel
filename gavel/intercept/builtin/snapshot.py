"""SnapshotWrap: capture the scope before a mutating call is dispatched (design 6.3, 4.7).

The capture serves verification, the collateral diff and rollback; the executor keeps it for the dispatch
(snapshot_for) and the DispatchResult carries it on to SettleVerifyWrap. In shadow the executor refuses the write
(ShadowWrite) before any I/O: the pipeline logs host_error:ShadowWrite and the call dispatches as if the wrap were
absent (wraps.py). A risk: read call is passed straight through and logs nothing (applies_to), and so is a call
whose manifest declares no snapshot plan (design 6.3: without a capture it cannot be rolled back).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from gavel.change.rows import kind_of
from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Hook, InterceptContext, Kind, Mode, ToolOutcome

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor, SnapshotRef

TARGET_SET_CHANGED = "target_set_changed"


def _running(names: object) -> list[str] | None:
    """A running-dependents list as sorted lower-case names; None when it is not a list of names."""
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return None
    return sorted(n.lower() for n in names)


def _snapshot_running(snap: SnapshotRef, name: object) -> list[str] | None:
    """The target's running dependents as the snapshot saw them; None when the snapshot cannot say."""
    if not isinstance(name, str):
        return None
    row = next((r for k, r in snap.scope.items() if k.lower() == f"service:{name}".lower()), None)
    deps = row.get("dependents") if isinstance(row, dict) else None
    if not isinstance(deps, list) or not all(isinstance(d, dict) for d in deps):
        return None
    return _running([d.get("name") for d in deps if d.get("status") == "Running"])


class SnapshotWrap:
    id = "snapshot"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 20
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
        shadow = ctx.attrs.get("interceptor_mode") == "shadow"
        approved = self.executor.cached_preview(ctx.step_id, call.id, call.args_hash)
        if call.manifest.snapshot is None:
            # The manifest declares nothing to capture: no snapshot, so no rollback (a rollback response becomes
            # escalate) and no collateral diff. A call approved against a preview cannot be re-checked: refused.
            if approved is not None:
                return ToolOutcome(status="not_executed", error=TARGET_SET_CHANGED)
            return await call_next(ctx)
        snap = await self.executor.snapshot(call, approved, step_id=ctx.step_id, shadow=shadow)
        if approved is not None and kind_of(call.manifest) == "service":
            # The call was approved against this preview (design 4.7): a target set that changed since is refused,
            # and so is one either side cannot state (fail closed). A task or a process call has no target set:
            # the executor checks its identity against the approved preview instead (P1, D8).
            before = _running(approved.facts.get("running_dependents"))
            now = _snapshot_running(snap, call.args.get("name"))
            if before is None or now is None or before != now:
                return ToolOutcome(status="not_executed", error=TARGET_SET_CHANGED)
        return await call_next(dataclasses.replace(ctx, snapshot_ref=snap.ref))

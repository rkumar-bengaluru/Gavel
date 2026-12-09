"""ApprovalGate: destructive tools need a human (design 4.6, 9.5)."""

from __future__ import annotations

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Escalate, Hook, InterceptContext, Kind, Mode, Verdict


class ApprovalGate:
    id = "approval_gate"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 90
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, *, mode: Mode = "enforce") -> None:
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        if ctx.tool.manifest.risk == "destructive":
            return Escalate("destructive tool")
        return None

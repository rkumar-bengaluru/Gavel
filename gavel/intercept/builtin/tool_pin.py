"""ToolPin: the tool definition hash must match its pinned hash (design 4.6, 10.3)."""

from __future__ import annotations

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Deny, Hook, InterceptContext, Kind, Mode, Verdict
from gavel.tools.registry import ToolRegistry


class ToolPin:
    id = "tool_pin"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 20
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, registry: ToolRegistry, *, mode: Mode = "enforce") -> None:
        self.registry = registry
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        resolved = self.registry.resolve(ctx.tool.name)
        key = resolved[0] if resolved is not None else (ctx.tool.server, ctx.tool.name)
        if self.registry.pin_status(key) != "ok":
            return Deny("tool_definition_changed")
        return None

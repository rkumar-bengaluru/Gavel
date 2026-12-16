"""ManifestGate: the tool must exist in the manifest and be model-visible (design 4.6)."""

from __future__ import annotations

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Deny, Hook, InterceptContext, Kind, Mode, Verdict
from gavel.tools.registry import ToolRegistry


def unavailable_text(registry: ToolRegistry, name: str) -> str:
    return f"Tool '{name}' is not available. Available tools: {', '.join(s.name for s in registry.specs())}"


class ManifestGate:
    id = "manifest_gate"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, registry: ToolRegistry, *, mode: Mode = "enforce") -> None:
        self.registry = registry
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        name = ctx.tool.name
        if self.registry.resolve(name) is not None:
            return None
        return Deny(reason="tool_not_available", model_message=unavailable_text(self.registry, name))

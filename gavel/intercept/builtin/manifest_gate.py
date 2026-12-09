"""ManifestGate: the tool must exist in the manifest and be model-visible (design 4.6)."""

from __future__ import annotations

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Deny, Hook, InterceptContext, Kind, Mode, Verdict
from gavel.tools.manifest import ToolManifest


class ManifestGate:
    id = "manifest_gate"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, manifests: dict[str, ToolManifest], *, mode: Mode = "enforce") -> None:
        self.manifests = manifests
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        name = ctx.tool.name
        m = self.manifests.get(name)
        if m is not None and m.model_visible:
            return None
        visible = sorted(n for n, x in self.manifests.items() if x.model_visible)
        return Deny(
            reason="tool_not_available",
            model_message=f"Tool '{name}' is not available. Available tools: {', '.join(visible)}",
        )

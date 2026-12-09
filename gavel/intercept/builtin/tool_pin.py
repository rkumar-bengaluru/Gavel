"""ToolPin: the tool definition hash must match its pinned hash (design 4.6, 10.3)."""

from __future__ import annotations

from collections.abc import Iterable

from gavel.core.canon import sha256_hex
from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Deny, Hook, InterceptContext, Kind, Mode, Verdict
from gavel.models.base import ToolSpec


def spec_hash(spec: ToolSpec) -> str:
    return sha256_hex(spec.model_dump(mode="json"))


def compute_pins(specs: Iterable[ToolSpec]) -> dict[str, str]:
    return {s.name: spec_hash(s) for s in specs}


class ToolPin:
    id = "tool_pin"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 20
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, pins: dict[str, str], current: dict[str, ToolSpec], *, mode: Mode = "enforce") -> None:
        self.pins = pins
        self.current = current
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        name = ctx.tool.name
        pin = self.pins.get(name)
        spec = self.current.get(name)
        if pin is None or spec is None or spec_hash(spec) != pin:
            return Deny("tool_definition_changed")
        return None

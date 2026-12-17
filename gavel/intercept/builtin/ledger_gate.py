"""LedgerGate: no call repeats or races an unconfirmed outcome, and no run ends over one (design 6.8, 6.9, 9.5).

It reads the executor's ledger (design 4.11) at evaluation time, so the Pipeline must own the same executor
(Pipeline.__init__ refuses another one: an empty ledger here would be a silent fail-open, second review C10).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from gavel.change.rows import same_resource
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    Verdict,
)

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor


class LedgerGate:
    id = "ledger"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL, Hook.OUTPUT})
    priority = 40
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, executor: ChangeExecutor, *, mode: Mode = "enforce") -> None:
        self.executor = executor
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        ledger = self.executor.ledger  # type: ignore[attr-defined]
        if ctx.hook == Hook.OUTPUT:
            # Any open entry: the run halts and no "done" claim passes (6.8).
            return Deny("unknown_outcomes_open") if ledger.report()["unknown"] else None
        call = ctx.tool
        assert call is not None
        if call.manifest.risk == "read":
            return None
        if ledger.open_for(call.server, call.name, call.args_hash) is not None:
            return Deny(
                "unknown_outcome_open",
                f"An earlier identical '{call.shown}' call has not been confirmed; Gavel will not send it again. "
                "Read the current state with services_get, or call escalate.",
            )
        if any(e["server"] == call.server and same_resource(call, e["target"]) for e in ledger.report()["unknown"]):
            return Escalate("open_ledger_same_resource")  # 9.5: another change to this resource is unconfirmed (P2)
        return None

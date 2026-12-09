"""BudgetGate: halts the loop when a budget is exhausted (design 9.2)."""

from __future__ import annotations

from gavel.core.budgets import Budgets, BudgetState
from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Halt, Hook, InterceptContext, Kind, Mode, Verdict


class BudgetGate:
    id = "budget"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.LOOP_TICK})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, budgets: Budgets, state: BudgetState, *, mode: Mode = "enforce") -> None:
        self.budgets = budgets
        self.state = state  # shared with the loop, which updates it
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        reason = self.state.exceeded(self.budgets)
        return Halt(reason) if reason else None

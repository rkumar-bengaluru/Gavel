"""Loop budgets (design §9.2)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Budgets:
    tokens: int
    steps: int = 30
    wall_s: float = 1200
    parse_failures: int = 3


@dataclass
class BudgetState:
    started: float = field(default_factory=time.monotonic)
    steps: int = 0
    tokens_used: int = 0
    parse_streak: int = 0

    def start(self) -> None:
        """Start the wall clock. The loop calls this just before run.started, so setup is not charged."""
        self.started = time.monotonic()

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def exceeded(self, b: Budgets) -> str | None:
        if self.steps >= b.steps:
            return "budget:steps"
        if self.elapsed_ms() >= b.wall_s * 1000:
            return "budget:wall"
        if self.tokens_used >= b.tokens:
            return "budget:tokens"
        return None

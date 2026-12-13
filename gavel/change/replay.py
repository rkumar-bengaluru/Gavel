"""ReplayChangeExecutor (design 4.11, plan D7): the in-process executor's logic on the recorded clock.

The probe reads need nothing here: they are harness reads, which replay's RecordedTransport serves through the
real Dispatcher like every other transport call; the recorded servers (`servers`) pick the probe server live
used (M4a Task 3). What the executor adds is its clock: every reading it took live is logged (`clock_reads` of
settle.polled and verification.completed, Task 11) and served back in order, and `sleep` returns at once.
Its authority and fingerprint are the recorded config.port.executor.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.probes import McpProbes, Probes
from gavel.core import kinds
from gavel.intercept.contract import ReplayDivergence

if TYPE_CHECKING:
    from gavel.core.events import Event
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

_CLOCK_KINDS = (kinds.SETTLE_POLLED, kinds.VERIFICATION_COMPLETED)


def _reading(v: Any) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


class RecordedClock:
    """Serves, in log order, every recorded clock read. Exhausted or malformed, it raises ReplayDivergence (the
    first is kept in `divergence`)."""

    def __init__(self, recorded: Sequence[Event]) -> None:
        self._readings: list[float | None] = []
        for e in recorded:
            if e.kind in _CLOCK_KINDS:
                reads = e.payload.get("clock_reads", [])
                self._readings += [_reading(v) for v in reads] if isinstance(reads, list) else [None]
        self._n = 0
        self.divergence: ReplayDivergence | None = None

    def now(self) -> float:
        n = self._n
        self._n += 1
        value = self._readings[n] if n < len(self._readings) else None
        if value is None:
            got = "none left" if n >= len(self._readings) else "a malformed recorded reading"
            div = ReplayDivergence(0, "a recorded clock read", got)
            if self.divergence is None:
                self.divergence = div
            raise div
        return value

    async def sleep(self, s: float) -> None:
        return None


def _recorded_executor(recorded: Sequence[Event]) -> dict:
    started = next((e for e in recorded if e.kind == kinds.RUN_STARTED), None)
    ex: Any = started.payload if started is not None else None
    for key in ("fingerprint", "config", "port", "executor"):
        ex = ex.get(key) if isinstance(ex, dict) else None
    if not isinstance(ex, dict) or not isinstance(ex.get("id"), str) or ex.get("authority") not in ("gavel", "broker"):
        raise ReplayDivergence(0, "a recorded config.port.executor", ex)
    return copy.deepcopy(ex)


class ReplayChangeExecutor(InProcessChangeExecutor):
    def __init__(
        self, registry: ToolRegistry, recorded: Sequence[Event], *, probes_factory: Callable[..., Probes] = McpProbes,
        servers: Sequence[ServerSpec] = (),
    ) -> None:
        self._recorded_fp = _recorded_executor(recorded)
        super().__init__(registry, clock=RecordedClock(recorded), probes_factory=probes_factory, servers=servers)
        self.authority = self._recorded_fp["authority"]

    def fingerprint(self) -> dict:
        return copy.deepcopy(self._recorded_fp)

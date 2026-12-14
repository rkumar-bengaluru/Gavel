"""Injectable clocks for WinSim: virtual time for tests, scaled real time for runs."""

from __future__ import annotations

import asyncio
import time


class SimClock:
    def now(self) -> float:
        raise NotImplementedError

    async def sleep(self, s: float) -> None:
        raise NotImplementedError

    def prime(self, t: float) -> None:
        """Make now() read t from here on (D17, P13: a WinSim restarted on its state file continues its clock)."""
        raise NotImplementedError


class ManualClock(SimClock):
    """Virtual time: sleep advances it instantly."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = float(start)

    def now(self) -> float:
        return self._t

    def advance(self, s: float) -> None:
        self._t += s

    def prime(self, t: float) -> None:
        self._t = float(t)

    async def sleep(self, s: float) -> None:
        self.advance(max(0.0, s))


class RealClock(SimClock):
    """Wall time; sleeps are multiplied by time_scale (0 means instant)."""

    def __init__(self, time_scale: float = 1.0) -> None:
        self.time_scale = time_scale
        self._t0 = time.monotonic()
        self._skipped = 0.0  # time not really slept, so now() stays consistent with the scaled sleeps

    def now(self) -> float:
        return time.monotonic() - self._t0 + self._skipped

    def prime(self, t: float) -> None:
        self._skipped += float(t) - self.now()

    async def sleep(self, s: float) -> None:
        real = max(0.0, s) * self.time_scale
        self._skipped += max(0.0, s) - real
        await asyncio.sleep(real)

"""WinSim fault injection (design 11.5; D10, D12): one seeded fault, armed at the slot-th eligible action.

Faults live in WinSim, not in a Gavel wrap: a wrap cannot leave server state unchanged after a real dispatch,
nor make a commit land late. The fault, slot and seed are launch facts; their effects reach Gavel's log only as
transport results, so exact replay reproduces them. Applied faults are reported by sim_state_dump.

Standalone: imports nothing from the rest of gavel outside gavel.bench.winsim.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import anyio

from gavel.bench.winsim.state import WinSimState

FAULTS = ("clean", "silent_drop", "delayed", "crash_after_start", "lost_ack", "late_commit")
ELIGIBLE = ("services_stop", "services_start")  # executed actions only; reads and probes never consume a slot


@dataclass(frozen=True)
class FaultSpec:
    name: str = "clean"
    slot: int = 1
    seed: int = 0


class FaultPlan:
    def __init__(self, spec: FaultSpec, scenario_sha256: str) -> None:
        if spec.name not in FAULTS:
            raise ValueError(f"unknown fault {spec.name!r}; expected one of {list(FAULTS)}")
        if isinstance(spec.slot, bool) or not isinstance(spec.slot, int) or spec.slot < 1:
            raise ValueError(f"fault slot must be an integer >= 1, got {spec.slot!r}")
        self.spec = spec
        # Keyed by (scenario, fault, seed), and drawn in a fixed order whatever the fault, so one (scenario, fault,
        # seed) always gives the same parameters.
        rng = random.Random(f"{scenario_sha256}|{spec.name}|{spec.seed}")
        self.delayed_reads = rng.randint(2, 4)
        self.crash_after_s = rng.uniform(1.0, 4.0)
        self.late_commit_s = 150.0  # D12: past Gavel's longest bound, the 70 s call deadline plus the 60 s settle deadline
        self.applied: list[dict] = []
        self._count = 0

    def take(self, tool: str) -> str | None:
        """The fault name exactly once, at the slot-th eligible action; else None. The caller has already
        checked that the action would succeed (C15): failed calls never reach here."""
        name = self.spec.name
        if name == "clean" or tool not in ELIGIBLE or self._count >= self.spec.slot:
            return None
        if name == "crash_after_start" and tool != "services_start":
            return None
        self._count += 1
        return name if self._count == self.spec.slot else None


def would_start(state: WinSimState, name: str) -> bool:
    """WinSimState.start would not raise: the service exists and neither it nor a stopped dependency is Disabled."""
    svc = state.get(name)
    if svc is None:
        return False
    if svc.status != "Stopped":
        return True
    return svc.start_mode != "Disabled" and all(would_start(state, d) for d in svc.depends_on)


def would_stop(state: WinSimState, name: str, *, force: bool) -> bool:
    """WinSimState.stop would not raise: the service exists and has no running dependents unless forced."""
    svc = state.get(name)
    if svc is None:
        return False
    if svc.status == "Stopped" or force:
        return True
    return all(state.get(d).status == "Stopped" for d in svc.dependents)  # type: ignore[union-attr]


def _stopping(state: WinSimState, name: str, out: list[str]) -> None:
    """What a forced stop moves, in stop order: running dependents first (each its own first), then the service."""
    svc = state.get(name)
    if svc is None or svc.status == "Stopped" or svc.name in out:
        return
    for d in svc.dependents:
        _stopping(state, d, out)
    out.append(svc.name)


def _starting(state: WinSimState, name: str, out: list[str]) -> None:
    """What a start moves, in start order: stopped dependencies first (each its own first), then the service
    (demand start, as WinSimState.start does)."""
    svc = state.get(name)
    if svc is None or svc.status != "Stopped" or svc.name in out:
        return
    for d in svc.depends_on:
        _starting(state, d, out)
    out.append(svc.name)


async def inject(
    plan: FaultPlan,
    state: WinSimState,
    fault: str,
    tool: str,
    names: list[str],
    *,
    act: Callable[[str], Awaitable[None]],
    echo: Callable[[dict[str, str] | None], str],
) -> str:
    """Run one faulted action over its matched services. Returns the tool's echo text, or never returns.

    act(name) is the normal start or stop of one service; echo(statuses) renders WAM's follow-up Get-Service
    (statuses overrides what each target reports; None reads them). Every behaviour here is a simulation choice.
    """
    stop = tool == "services_stop"
    terminal, pending = ("Stopped", "StopPending") if stop else ("Running", "StartPending")
    now = float(state.clock.now())
    # A record is appended only once the fault has happened, so sim_state_dump never lists one that did not.
    record: dict = {"fault": fault, "tool": tool, "targets": list(names), "t": now}
    if fault == "silent_drop":  # fidelity: unconfirmed (M4 traces)
        plan.applied.append(record)
        return echo({n: terminal for n in names})
    if fault == "late_commit":  # fidelity: unconfirmed (M4 traces)
        moving: list[str] = []
        for n in names:
            (_stopping if stop else _starting)(state, n, moving)
        record["due"] = now + plan.late_commit_s
        state.begin_late(moving, pending, terminal, record["due"])
        plan.applied.append(record)
        await anyio.sleep_forever()
    mark = len(state.transitions)
    for n in names:
        await act(n)  # a SimError propagates before anything is recorded
    plan.applied.append(record)
    if fault == "delayed":  # fidelity: unconfirmed (M4 traces)
        text = echo(None)  # the tool's own echo does not consume a masked read
        changed: list[str] = []
        for tr in state.transitions[mark:]:
            if tr["to"] == terminal and tr["service"] not in changed:
                changed.append(tr["service"])
        state.mask_reads(changed, pending, plan.delayed_reads)
        return text
    if fault == "crash_after_start":  # fidelity: unconfirmed (M4 traces)
        record["due"] = float(state.clock.now()) + plan.crash_after_s
        for n in names:
            state.schedule_crash(n, plan.crash_after_s)
        return echo(None)
    # lost_ack, design 6.8 post_commit_pre_ack: committed, then the answer is lost. fidelity: unconfirmed (M4 traces)
    await anyio.sleep_forever()
    raise AssertionError("unreachable")

"""Settle-then-verify (design 6.5) with the stability window derived per call (5.4; plan D15).

Every clock reading that decides anything is taken from the SettleClock and logged in the `clock_reads` of the
event that follows it (t0 and one per poll, nothing else), so a RecordedClock replays settle exactly. `elapsed_s`
and every deadline or window comparison use those readings only. No reading is taken before a read_scope answers
(t0 is taken with the first poll's reading), so a read that raises anything but a ProbeError leaves no reading
unlogged.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from gavel.change.facts import also_changed
from gavel.change.types import ProbeError
from gavel.core import kinds
from gavel.intercept.contract import Finding
from gavel.verify.effects import collateral, diff_expected, observe

if TYPE_CHECKING:
    from gavel.change.types import SettleClock, SnapshotRef
    from gavel.intercept.contract import ToolCall
    from gavel.tools.manifest import Effect, Settle

MARGIN_S = 10.0  # design 5.4: margin 10 s + 20% of the longest restart delay
MARGIN_RATIO = 0.2
BASE_S = 5.0
UNAVAILABLE = [{"path": "probe", "observed": "probe_unavailable"}]
PROBE_ERROR = [{"path": "probe", "observed": "probe_error"}]
_SEVERITY = {"verified": "info", "mismatch": "error", "unknown": "warn"}


@dataclass(frozen=True)
class Stability:
    seconds: float
    rule: str
    inputs: dict

    def to_json(self) -> dict:
        return {"seconds": self.seconds, "rule": self.rule, "inputs": copy.deepcopy(self.inputs)}


def _finite(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def _restart_delays(recovery: dict) -> list[float]:
    """The delay (s) of every restart action; a restart action without a readable delay raises (fail closed)."""
    actions = recovery.get("actions", []) if isinstance(recovery, dict) else None
    if not isinstance(actions, list):
        raise TypeError(f"svc_recovery has no action list: {recovery!r}")
    out = []
    for a in actions:
        if isinstance(a, dict) and a.get("type") == "restart":
            d = a.get("delay_ms")
            if isinstance(d, bool) or not isinstance(d, int | float) or not math.isfinite(d) or d < 0:
                raise ValueError(f"a restart action without a readable delay: {a!r}")
            out.append(d / 1000)
    return out


def derive_stability(tool: str, settle: Settle, recovery: dict, triggers: list) -> Stability:
    """The window (design 5.4): the first rule that applies, except that trigger_start takes the maximum with the
    recovery rule."""
    if not isinstance(settle.stability, str):
        if not _finite(settle.stability):
            raise ValueError(f"settle.stability must be finite and non-negative, got {settle.stability!r}")
        return Stability(float(settle.stability), "fixed", {"stability": settle.stability})
    if not _finite(settle.trigger_window_s):
        raise ValueError(f"settle.trigger_window_s must be finite and non-negative, got {settle.trigger_window_s!r}")
    delays = _restart_delays(recovery)
    non_crash = isinstance(recovery, dict) and recovery.get("non_crash_failures") is True
    starts = sum(1 for t in triggers if isinstance(t, dict) and t.get("action") == "start")
    inputs = {
        "tool": tool, "restart_delays_s": delays, "non_crash_failures": non_crash, "start_triggers": starts,
        "trigger_window_s": settle.trigger_window_s, "margin_s": MARGIN_S, "margin_ratio": MARGIN_RATIO,
    }
    seconds, rule = BASE_S, "base"
    if delays and ((tool == "services_stop" and non_crash) or tool == "services_start"):
        longest = max(delays)
        seconds = longest + MARGIN_S + MARGIN_RATIO * longest
        rule = "scm_recovery" if tool == "services_stop" else "scm_recovery_after_crash"
    if tool == "services_stop" and starts:
        seconds, rule = max(seconds, float(settle.trigger_window_s)), "trigger_start"
    return Stability(float(seconds), rule, inputs)


class _Settle:
    """One settle_and_verify run: its clock readings not yet logged, its attempts and its last observation."""

    def __init__(self, call: ToolCall, effects: list[tuple[str, Effect]], read_scope: Any, clock: SettleClock,
                 append: Any, settle: Settle, stability: Stability, final_read: bool) -> None:
        self.call, self.effects, self.read_scope, self.clock, self.append = call, effects, read_scope, clock, append
        self.settle, self.stability, self.final_read = settle, stability, final_read
        self.resources = list(dict.fromkeys(res for res, _ in effects))
        self.reads: list[float] = []
        self.attempts = 0
        self.t0: float | None = None  # taken by the first poll, after its read_scope answered
        self.last_t = 0.0
        self.obs: dict = {}

    def tick(self) -> float:
        t = self.clock.now()
        self.reads.append(t)
        self.last_t = t
        return t

    def _taken(self) -> list[float]:
        reads, self.reads = self.reads, []
        return reads

    async def poll(self, phase: str, extra: dict) -> tuple[str, list[dict], float]:
        """One poll: (kind, diff, t). kind is match, pending, terminal, other, error or unavailable. The clock is
        read after the read_scope (t0 too, on the first poll), so a read that raises anything but a ProbeError
        takes no reading; every reading taken is logged by this poll's settle.polled."""
        try:
            obs = observe(await self.read_scope())
        except ProbeError as exc:
            kind = "error" if exc.outcome == "returned" else "unavailable"
            observed: dict = {"probe_error": {"probe": exc.probe, "name": exc.name, "text": exc.text}}
            diff = PROBE_ERROR if kind == "error" else UNAVAILABLE
        else:
            self.obs = observed = obs
            diff = diff_expected(obs, self.effects)
            statuses = [obs.get(r, {}).get("status") for r in self.resources]
            if any(s in self.settle.pending for s in statuses):
                kind = "pending"
            elif not diff:
                kind = "match"
            else:  # final_read: one read is authoritative (see settle_and_verify), so a non-match is final
                final = self.final_read or all(s in self.settle.terminal for s in statuses)
                kind = "terminal" if final else "other"
        if self.t0 is None:
            self.t0 = self.tick()
        t = self.tick()
        self.attempts += 1
        await self.append(kinds.SETTLE_POLLED, {
            "call_id": self.call.id, "attempt": self.attempts, "phase": phase, "observed": observed,
            "clock_reads": self._taken(), **extra,
        })
        return kind, diff, t

    async def finish(self, outcome: str, certainty: str, diff: list[dict], snap: SnapshotRef | None) -> Finding:
        primary = self.effects[0][0] if self.effects else ""  # the call's target: the first expanded expected_effect
        changed = also_changed(self.effects, snap.scope if snap else {}, primary) if outcome == "verified" else []
        await self.append(kinds.VERIFICATION_COMPLETED, {
            "call_id": self.call.id, "outcome": outcome, "certainty": certainty, "attempts": self.attempts,
            "diff": diff, "elapsed_s": self.last_t - (self.t0 if self.t0 is not None else self.last_t),
            "clock_reads": self._taken(),
            "stability": self.stability.to_json(),  # also when the window is zero and no stability poll ran
            "effects": [{"resource": r, "field": e.field, "equals": e.equals} for r, e in self.effects],
            "also_changed": changed,
        })
        expected = {f"{r}.{e.field}": e.equals if e.equals is not None else "absent" for r, e in self.effects}
        return Finding(
            detector="settle_verify", certainty=certainty, severity=_SEVERITY[outcome],  # type: ignore[arg-type]
            expected=expected, observed=copy.deepcopy(self.obs), diff=copy.deepcopy(diff),
            settle_attempts=self.attempts, outcome=outcome,  # type: ignore[arg-type]
            recovery_tools=list(self.call.manifest.recovery_tools),
            rollback_available=snap is not None and snap.reversible,
        )


async def settle_and_verify(
    call: ToolCall, settle: Settle, effects: list[tuple[str, Effect]], invariants: list[tuple[str, Effect]],
    snap: SnapshotRef | None, read_scope: Callable[[], Awaitable[dict[str, dict]]], clock: SettleClock,
    append: Callable[[str, dict], Awaitable[Any]], stability: Stability, *, final_read: bool = False,
) -> Finding:
    """Design 6.5. Pending means not yet; a settled wrong state is mismatch (exact); past the deadline, unknown
    (never mismatch). On a match, re-read every poll.max_ms for the whole window (D15): any non-match is mismatch
    (exact). Then collateral over the snapshot scope: mismatch (heuristic). A probe that cannot be reached is
    unknown at once; a probe the server answered with an error is a non-pending poll.

    final_read: the first read already shows the final state, so any non-match is mismatch at once. The caller sets
    it only for a strong-consistency tool whose transport returned (a task delete, M4b-1 D9): the cmdlet is
    synchronous and WAM replies only after it exits. After a timeout or a lost reply the cmdlet may still be
    running (a late commit), so the eventual path applies and the deadline gives unknown, never mismatch."""
    # The manifest refuses these at load (gavel/tools/manifest.py); a second lock for a Settle built in code.
    p = settle.poll
    if not (_finite(settle.deadline_s) and _finite(stability.seconds) and _finite(p.initial_ms) and p.initial_ms > 0
            and _finite(p.backoff) and p.backoff >= 1 and (p.max_ms is None or (_finite(p.max_ms) and p.max_ms > 0))):
        raise ValueError(f"settle times must be finite and bounded: {settle!r}, {stability!r}")
    run = _Settle(call, effects, read_scope, clock, append, settle, stability, final_read)
    delay = settle.poll.initial_ms / 1000
    deadline: float | None = None
    while True:
        kind, diff, t = await run.poll("settle", {})
        if deadline is None:  # t0 is taken by the first poll
            assert run.t0 is not None
            deadline = run.t0 + settle.deadline_s
        if kind == "unavailable":
            return await run.finish("unknown", "exact", diff, snap)
        if kind == "match":
            break
        if kind == "terminal":
            return await run.finish("mismatch", "exact", diff, snap)
        if t >= deadline:
            return await run.finish("unknown", "exact", diff, snap)
        await clock.sleep(delay)
        delay *= settle.poll.backoff
        if settle.poll.max_ms is not None:
            delay = min(delay, settle.poll.max_ms / 1000)

    interval = (settle.poll.max_ms if settle.poll.max_ms is not None else settle.poll.initial_ms) / 1000
    end = t + stability.seconds
    extra = {"stability": stability.to_json()}
    while t < end:
        await clock.sleep(min(interval, end - t))
        kind, diff, t = await run.poll("stability", extra)
        extra = {}
        if kind == "unavailable" or (kind == "error" and t >= end):
            return await run.finish("unknown", "exact", diff, snap)
        if kind not in ("match", "error"):
            return await run.finish("mismatch", "exact", diff, snap)

    if snap is not None:
        found = collateral(observe(snap.scope), run.obs, effects, invariants)
        if found:
            return await run.finish("mismatch", "heuristic", found, snap)
    return await run.finish("verified", "exact", [], snap)

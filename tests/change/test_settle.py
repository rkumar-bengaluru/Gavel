"""Settle-then-verify with the derived stability window (Task 11; design 5.4, 6.5, 6.7; plan D15)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from change_fixtures import call, live, replay

from gavel.bench.winsim.clock import ManualClock
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import RecordedClock
from gavel.change.settle import Stability, derive_stability, settle_and_verify
from gavel.change.types import DispatchResult, ExecutorPorts, ProbeError, SnapshotRef
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import TransportResult
from gavel.tools import local_registry
from gavel.tools.manifest import Effect, Settle
from gavel.verify.effects import collateral, diff_expected, observe

REG = local_registry()


def _settle(tool: str = "services_stop", stability: object = "derived") -> Settle:
    s = REG.manifest(("windows-admin-mcp", tool)).settle
    assert s is not None
    return s.model_copy(update={"stability": stability})


def _row(name: str, status: str, **extra: object) -> dict:
    return {"name": name, "status": status, "start_mode": "Automatic", **extra}


class Script:
    """A fake read_scope: reads[i] is the i-th read's {resource: status}; the last one repeats."""

    def __init__(self, reads: list[dict[str, str]]) -> None:
        self.reads = reads
        self.n = 0

    async def __call__(self) -> dict[str, dict]:
        r = self.reads[min(self.n, len(self.reads) - 1)]
        self.n += 1
        return {res: _row(res.removeprefix("service:"), st) for res, st in r.items()}


class Timed:
    """A fake read_scope driven by a ManualClock: status(t) for one resource."""

    def __init__(self, clock: ManualClock, res: str, status) -> None:
        self.clock, self.res, self.status = clock, res, status

    async def __call__(self) -> dict[str, dict]:
        return {self.res: _row(self.res.removeprefix("service:"), self.status(self.clock.now()))}


class Events:
    def __init__(self) -> None:
        self.events: list[SimpleNamespace] = []

    async def __call__(self, kind: str, payload: dict) -> None:
        self.events.append(SimpleNamespace(kind=kind, payload=json.loads(json.dumps(payload))))

    def of(self, kind: str) -> list[dict]:
        return [e.payload for e in self.events if e.kind == kind]

    def as_tuples(self) -> list[tuple[str, dict]]:
        return [(e.kind, e.payload) for e in self.events]


STOPPED = Effect(resource="service:{name}", field="status", equals="Stopped")
RUNNING = Effect(resource="service:{name}", field="status", equals="Running")
BASE = Stability(5.0, "base", {})


def _snap(scope: dict, *, reversible: bool = True, recovery: dict | None = None, triggers: list | None = None):
    return SnapshotRef(ref="r", scope=scope, inverse=(), reversible=reversible, recovery=recovery or {},
                       triggers=triggers or [])


async def _run(read_scope, clock, *, tool="services_stop", effect=STOPPED, invariants=(), snap=None,
               stability=BASE, settle=None):
    ev = Events()
    c = call(REG, tool, {"name": "Spooler"})
    f = await settle_and_verify(
        c, settle or _settle(tool), [("service:Spooler", effect)], list(invariants), snap, read_scope, clock, ev,
        stability,
    )
    return f, ev


# --- settle (design 6.5) ----------------------------------------------------------------------------------


async def test_pending_is_not_yet():
    clock = ManualClock()
    reads = [{"service:Spooler": "StopPending"}] * 3 + [{"service:Spooler": "Stopped"}]
    f, ev = await _run(Script(reads), clock)
    assert f.outcome == "verified" and f.certainty == "exact" and f.diff == []
    polls = ev.of(kinds.SETTLE_POLLED)
    phases = [p["phase"] for p in polls]
    assert phases[:4] == ["settle"] * 4 and set(phases[4:]) == {"stability"}
    assert f.settle_attempts == len(polls) == 4 + len(phases[4:]) and len(phases[4:]) >= 1
    assert [p["attempt"] for p in polls] == list(range(1, len(polls) + 1))
    assert [p["observed"]["service:Spooler"]["status"] for p in polls[:4]] == ["StopPending"] * 3 + ["Stopped"]
    # Backoff 0.5, 0.75, 1.125 s; the window starts at the matching poll and its final read is at or after its end.
    match_t = polls[3]["clock_reads"][-1]
    assert match_t == pytest.approx(2.375)
    assert polls[-1]["clock_reads"][-1] >= match_t + 5.0
    assert all(p["clock_reads"][-1] < match_t + 5.0 for p in polls[4:-1])
    (done,) = ev.of(kinds.VERIFICATION_COMPLETED)
    assert done["outcome"] == "verified" and done["attempts"] == f.settle_attempts
    assert done["elapsed_s"] == polls[-1]["clock_reads"][-1] - polls[0]["clock_reads"][0]


async def test_deadline_gives_unknown_not_mismatch():
    clock = ManualClock()
    f, ev = await _run(Script([{"service:Spooler": "StopPending"}]), clock)
    assert f.outcome == "unknown"
    polls = ev.of(kinds.SETTLE_POLLED)
    assert {p["phase"] for p in polls} == {"settle"}
    assert polls[-1]["clock_reads"][-1] >= 60 > polls[-2]["clock_reads"][-1]
    (done,) = ev.of(kinds.VERIFICATION_COMPLETED)
    assert done["outcome"] == "unknown" and done["elapsed_s"] >= 60
    assert done["diff"] == [{"path": "service:Spooler.status", "expected": "Stopped", "observed": "StopPending"}]


async def test_terminal_wrong_state_mismatch_exact():
    f, _ = await _run(Script([{"service:Spooler": "Running"}]), ManualClock())
    assert (f.outcome, f.certainty, f.settle_attempts) == ("mismatch", "exact", 1)
    assert f.diff == [{"path": "service:Spooler.status", "expected": "Stopped", "observed": "Running"}]
    assert f.expected == {"service:Spooler.status": "Stopped"}
    assert f.observed == {"service:Spooler": _row("Spooler", "Running")}


async def test_non_pending_non_terminal_keeps_polling():
    """Paused is neither pending nor terminal for services_start: polling continues until it settles."""
    reads = [{"service:Spooler": "Paused"}] * 2 + [{"service:Spooler": "Stopped"}]
    f, _ = await _run(Script(reads), ManualClock(), tool="services_start", effect=RUNNING)
    assert (f.outcome, f.certainty, f.settle_attempts) == ("mismatch", "exact", 3)


async def test_stability_catches_crash():
    clock = ManualClock()
    status = Timed(clock, "service:Spooler", lambda t: "Running" if t < 3.0 else "Stopped")
    f, ev = await _run(status, clock, tool="services_start", effect=RUNNING)
    assert (f.outcome, f.certainty) == ("mismatch", "exact")
    polls = ev.of(kinds.SETTLE_POLLED)
    assert polls[-1]["phase"] == "stability"
    assert polls[-1]["observed"]["service:Spooler"]["status"] == "Stopped"
    assert f.diff == [{"path": "service:Spooler.status", "expected": "Running", "observed": "Stopped"}]
    # D15: re-read every max_ms (2 s) inside the window, not one sleep and a read at its end.
    assert [p["clock_reads"][-1] for p in polls] == [0.0, 2.0, 4.0]


async def test_stability_pending_is_a_mismatch():
    reads = [{"service:Spooler": "Stopped"}, {"service:Spooler": "StartPending"}]
    f, ev = await _run(Script(reads), ManualClock())
    assert (f.outcome, f.certainty) == ("mismatch", "exact")
    assert ev.of(kinds.SETTLE_POLLED)[-1]["phase"] == "stability"


async def test_fixed_zero_window_has_no_stability_polls():
    f, _ = await _run(Script([{"service:Spooler": "Stopped"}]), ManualClock(), stability=Stability(0.0, "fixed", {}))
    assert f.outcome == "verified" and f.settle_attempts == 1


# --- the stability window (design 5.4) --------------------------------------------------------------------

_RESTART_60 = {"actions": [{"type": "restart", "delay_ms": 60000}], "reset_s": 86400}
_START_TRIGGER = [{"type": "network", "action": "start", "subtype": "x"}]


@pytest.mark.parametrize(
    ("tool", "stability", "recovery", "triggers", "seconds", "rule"),
    [
        ("services_stop", "derived", {**_RESTART_60, "non_crash_failures": True}, [], 82.0, "scm_recovery"),
        ("services_stop", "derived", {**_RESTART_60, "non_crash_failures": False}, [], 5.0, "base"),
        ("services_stop", "derived", {"actions": [], "non_crash_failures": False}, _START_TRIGGER, 120.0,
         "trigger_start"),
        ("services_start", "derived",
         {"actions": [{"type": "restart", "delay_ms": 30000}], "non_crash_failures": False}, [], 46.0,
         "scm_recovery_after_crash"),
        ("services_stop", 7, {**_RESTART_60, "non_crash_failures": True}, _START_TRIGGER, 7.0, "fixed"),
        # The trigger rule takes the maximum with the recovery rule.
        ("services_stop", "derived",
         {"actions": [{"type": "restart", "delay_ms": 150000}], "non_crash_failures": True}, _START_TRIGGER,
         190.0, "trigger_start"),
        ("services_stop", "derived", {}, [{"type": "network", "action": "stop"}], 5.0, "base"),
        ("services_start", "derived", {"actions": [{"type": "none", "delay_ms": 0}]}, _START_TRIGGER, 5.0, "base"),
    ],
)
def test_stability_window_derived_rules(tool, stability, recovery, triggers, seconds, rule):
    s = derive_stability(tool, _settle(tool, stability), recovery, triggers)
    assert (s.seconds, s.rule) == (seconds, rule)
    assert isinstance(s.seconds, float)
    json.dumps(s.inputs)


def test_stability_restart_without_delay_fails_closed():
    with pytest.raises(ValueError):
        derive_stability("services_start", _settle("services_start"), {"actions": [{"type": "restart"}]}, [])


async def test_window_logged_in_settle_polled():
    recovery = {**_RESTART_60, "non_crash_failures": True}
    stab = derive_stability("services_stop", _settle(), recovery, [])
    f, ev = await _run(Script([{"service:Spooler": "Stopped"}]), ManualClock(), stability=stab)
    assert f.outcome == "verified"
    polls = ev.of(kinds.SETTLE_POLLED)
    assert "stability" not in polls[0]
    assert polls[1]["phase"] == "stability"
    assert polls[1]["stability"] == {"seconds": 82.0, "rule": "scm_recovery", "inputs": stab.inputs}
    assert stab.inputs["restart_delays_s"] == [60.0] and stab.inputs["non_crash_failures"] is True
    assert all("stability" not in p for p in polls[2:])
    assert polls[-1]["clock_reads"][-1] >= 82.0 > polls[-2]["clock_reads"][-1]


# --- collateral (design 6.5, 6.7) --------------------------------------------------------------------------


def test_effects_diff_and_collateral_are_sorted():
    before = {"service:B": _row("B", "Running"), "service:A": _row("A", "Running", dependents=[{"name": "B"}])}
    after = {"service:B": _row("B", "Stopped", start_mode="Manual"), "service:A": _row("A", "Stopped",
                                                                                         dependents=[])}
    obs = observe(after)
    assert list(obs) == ["service:A", "service:B"]
    expected = [("service:B", Effect(resource="x", field="status", equals="Stopped")),
                ("service:A", Effect(resource="x", field="status", equals="Paused"))]
    assert diff_expected(obs, expected) == [{"path": "service:A.status", "expected": "Paused", "observed": "Stopped"}]
    inv = [("service:A", Effect(resource="x", field="start_mode", unchanged=True))]
    # A.status changed but A.status is an expected effect; dependents mirrors other rows and is not compared.
    assert collateral(observe(before), obs, expected, inv) == [
        {"path": "service:B.start_mode", "expected": "Automatic", "observed": "Manual"},
    ]
    inv2 = [("service:A", Effect(resource="x", field="status", unchanged=True))]
    assert collateral(observe(before), obs, [], inv2) == [
        {"path": "service:A.status", "expected": "Running", "observed": "Stopped"},
        {"path": "service:B.start_mode", "expected": "Automatic", "observed": "Manual"},
        {"path": "service:B.status", "expected": "Running", "observed": "Stopped"},
    ]


class FakeWam:
    """The sim_probe_* reads of a few services, from a mutable status map, behind fake ExecutorPorts."""

    def __init__(self, statuses: dict[str, str], dependents: dict[str, list[str]]) -> None:
        self.statuses, self.dependents = statuses, dependents
        self.fail: TransportResult | None = None
        self.events = Events()

    async def read(self, key, args) -> TransportResult:
        if self.fail is not None:
            return self.fail
        tool, name = key[1].removeprefix("sim_probe_"), args["name"]
        value: object = {
            "svc_state": {"name": name, "status": self.statuses[name]},
            "svc_config": {"name": name, "display_name": name, "start_mode": "Automatic", "depends_on": []},
            "svc_dependents": [{"name": d, "status": self.statuses[d]} for d in self.dependents.get(name, [])],
            "svc_recovery": {"actions": [], "reset_s": 86400, "non_crash_failures": False},
            "svc_triggers": [],
        }[tool]
        return TransportResult(json.dumps(value), False, {})

    async def append(self, kind, payload, *, step_id=None, blobs=None):
        assert step_id == "step-9"
        await self.events(kind, payload)

    def executor(self, clock: ManualClock) -> InProcessChangeExecutor:
        ex = InProcessChangeExecutor(REG, clock=clock)

        async def act(c):
            raise AssertionError

        ex.bind(ExecutorPorts(read=self.read, act=act, append=self.append, put_blob=sha256_hex, origin_run_id="r"))
        return ex


def _dispatched(is_error: bool = False) -> DispatchResult:
    return DispatchResult(TransportResult("boom" if is_error else "ok", is_error, {}), 1, "ik", "dispatched")


async def test_collateral_change_is_heuristic_mismatch():
    wam = FakeWam({"Spooler": "Running", "Fax": "Running"}, {"Spooler": ["Fax"]})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler", "force": False})
    snap = await ex.snapshot(c, None, step_id="step-9")
    assert list(snap.scope) == ["service:Spooler", "service:Fax"]
    wam.statuses.update(Spooler="Stopped", Fax="Stopped")  # force=false, yet the dependent stopped too
    f = await ex.verify(c, _dispatched(), snap, step_id="step-9")
    assert (f.outcome, f.certainty) == ("mismatch", "heuristic")
    assert f.diff == [{"path": "service:Fax.status", "expected": "Running", "observed": "Stopped"}]
    assert f.recovery_tools == ["services_get", "services_start", "gavel.rollback", "escalate"]
    assert f.rollback_available is True
    (done,) = wam.events.of(kinds.VERIFICATION_COMPLETED)
    assert (done["outcome"], done["certainty"], done["diff"]) == ("mismatch", "heuristic", f.diff)


async def test_force_stop_dependents_are_expected_not_collateral():
    wam = FakeWam({"Spooler": "Running", "Fax": "Running"}, {"Spooler": ["Fax"]})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler", "force": True})
    snap = await ex.snapshot(c, None, step_id="step-9")
    wam.statuses.update(Spooler="Stopped", Fax="Stopped")
    f = await ex.verify(c, _dispatched(), snap, step_id="step-9")
    assert (f.outcome, f.diff) == ("verified", [])
    assert f.expected == {"service:Spooler.status": "Stopped", "service:Fax.status": "Stopped"}


async def test_error_result_still_verified():
    wam = FakeWam({"Spooler": "Running"}, {})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler"})
    snap = await ex.snapshot(c, None, step_id="step-9")
    wam.statuses["Spooler"] = "Stopped"  # a slow success reported as an error (design 6.5)
    f = await ex.verify(c, _dispatched(is_error=True), snap, step_id="step-9")
    assert f.outcome == "verified" and f.certainty == "exact"
    assert wam.events.of(kinds.SETTLE_POLLED)


async def test_verify_without_snapshot_checks_expected_effects_only():
    wam = FakeWam({"Spooler": "Stopped", "Fax": "Stopped"}, {"Spooler": ["Fax"]})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler"})
    f = await ex.verify(c, _dispatched(), None, step_id="step-9")
    assert f.outcome == "verified" and f.rollback_available is False
    assert f.expected == {"service:Spooler.status": "Stopped"}


async def test_probe_server_exited_gives_unknown():
    wam = FakeWam({"Spooler": "Running"}, {})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler"})
    snap = await ex.snapshot(c, None, step_id="step-9")
    wam.fail = TransportResult("server exited", True, {}, "server_exited")
    f = await ex.verify(c, _dispatched(), snap, step_id="step-9")
    assert (f.outcome, f.settle_attempts) == ("unknown", 1)
    assert f.diff == [{"path": "probe", "observed": "probe_unavailable"}]
    (done,) = wam.events.of(kinds.VERIFICATION_COMPLETED)
    assert done["outcome"] == "unknown" and done["diff"] == f.diff


async def test_probe_returned_error_keeps_polling():
    """A ProbeError on a returned read is a non-pending poll: polling continues (and a deadline is unknown)."""

    class Flaky(Script):
        async def __call__(self):
            self.n += 1
            if self.n <= 2:
                raise ProbeError("svc_state", "Spooler", "not json")
            return {"service:Spooler": _row("Spooler", "Stopped")}

    f, ev = await _run(Flaky([]), ManualClock(), stability=Stability(0.0, "fixed", {}))
    assert f.outcome == "verified" and f.settle_attempts == 3
    first = ev.of(kinds.SETTLE_POLLED)[0]
    assert first["observed"] == {"probe_error": {"probe": "svc_state", "name": "Spooler", "text": "not json"}}


async def test_transport_probe_error_is_unavailable():
    async def gone():
        raise ProbeError("svc_state", "Spooler", "server exited", outcome="server_exited")

    f, _ = await _run(gone, ManualClock())
    assert (f.outcome, f.diff) == ("unknown", [{"path": "probe", "observed": "probe_unavailable"}])


# --- exact replay of the clock -----------------------------------------------------------------------------


async def test_every_clock_read_logged():
    reads = [{"service:Spooler": "StopPending"}] * 3 + [{"service:Spooler": "Stopped"}]
    f, ev = await _run(Script(reads), ManualClock())
    logged = [t for e in ev.events for t in e.payload["clock_reads"]]
    assert len(logged) == 1 + f.settle_attempts  # t0 and one per poll, nothing else
    clock = RecordedClock(ev.events)
    f2, ev2 = await _run(Script(reads), clock)
    assert (f2, ev2.as_tuples()) == (f, ev.as_tuples())
    with pytest.raises(Exception, match="clock"):  # every recorded reading was used, exactly once
        clock.now()


async def test_verify_replays_through_the_pipeline(tmp_path):
    """Live WinSim on a ManualClock, then ReplayChangeExecutor over the recording: equal findings and events."""
    lv = await live(tmp_path)
    c = call(lv.pipeline.registry, "services_stop", {"name": "Spooler", "force": True})
    try:
        snap = await lv.executor.snapshot(c, None, step_id="step-1")
        await lv.state.stop("Spooler", force=True)
        f = await lv.executor.verify(c, _dispatched(), snap, step_id="step-1")
    finally:
        await lv.pipeline.aclose()
    assert f.outcome == "verified"
    rp, rex = await replay(tmp_path, lv)
    try:
        rsnap = await rex.snapshot(c, None, step_id="step-1")
        rf = await rex.verify(c, _dispatched(), rsnap, step_id="step-1")
    finally:
        await rp.aclose()
    assert rp.replay_divergence is None and rf == f
    strip = ("ts", "run_id", "hash", "prev_hash", "mode")
    a = [{k: v for k, v in e.to_dict().items() if k not in strip} for e in lv.log.events]
    b = [{k: v for k, v in e.to_dict().items() if k not in strip} for e in rp.log.events]
    assert a == b
    assert any(e.kind == kinds.VERIFICATION_COMPLETED and e.step_id == "step-1" for e in lv.log.events)


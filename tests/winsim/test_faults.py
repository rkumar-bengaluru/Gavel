"""WinSim fault injection (Task 9; spec 11.5, D10, D12): seeded faults armed at the slot-th eligible action."""

from __future__ import annotations

import asyncio
import json
import random

import anyio
import pytest
from mcp import MCPError
from test_server import BASIC, _call, _connect

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FAULTS, FaultPlan, FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.bench.winsim.wam_text import dump
from gavel.change.executor import InProcessChangeExecutor

TIMEOUT_S = 0.5  # the only real waits allowed: transport timeouts of at most 0.5 s
REQUEST_TIMEOUT = -32001


def _make(fault: FaultSpec | None, **kw):
    clock = ManualClock()
    sc = load_scenario(BASIC, clock=clock, seed=1)
    return clock, sc, build_server(sc, fault=fault, **kw)


async def _confirm(s, name: str, *, force: bool | None = None, timeout: float | None = None):
    args = {"name": name} if force is None else {"name": name, "force": force}
    text, err = await _call(s, "services_stop", args)
    assert not err, text
    cid = json.loads(text)["confirmationId"]
    res = await s.call_tool("confirm_action", {"confirmationId": cid}, read_timeout_seconds=timeout)
    return res.content[0].text, res.is_error


async def _status(s, name: str) -> str:
    text, err = await _call(s, "sim_probe_svc_state", {"name": name})
    assert not err, text
    return json.loads(text)["status"]


async def _faults(s) -> list[dict]:
    text, _ = await _call(s, "sim_state_dump")
    return json.loads(text)["faults"]


async def test_silent_drop_echo_success_state_unchanged():
    _, sc, server = _make(FaultSpec("silent_drop"))
    async with _connect(server) as s:
        text, err = await _confirm(s, "Spooler", force=True)
        assert not err and text == dump({"Name": "Spooler", "Status": 1})
        assert await _faults(s) == [{"fault": "silent_drop", "tool": "services_stop", "targets": ["Spooler"], "t": 0.0}]
    assert sc.state.get("Spooler").status == "Running"
    assert sc.state.get("Fax").status == "Running" and sc.state.transitions == []


async def test_silent_drop_direct_stop_when_confirmation_off():
    _, sc, server = _make(FaultSpec("silent_drop"), require_confirmation=False)
    async with _connect(server) as s:
        text, err = await _call(s, "services_stop", {"name": "W32Time"})
    assert not err and text == dump({"Name": "W32Time", "Status": 1})
    assert sc.state.get("W32Time").status == "Running"


async def test_delayed_masks_n_reads_as_pending():
    _, sc, server = _make(FaultSpec("delayed"))
    n = FaultPlan(FaultSpec("delayed"), sc.sha256).delayed_reads
    async with _connect(server) as s:
        text, err = await _confirm(s, "Spooler", force=True)
        assert not err and text == dump({"Name": "Spooler", "Status": 1})  # the echo does not consume a masked read
        assert sc.state.get("Spooler").status == "Stopped"  # the change applied
        assert [await _status(s, "Spooler") for _ in range(n + 1)] == ["StopPending"] * n + ["Stopped"]
        text, _ = await _call(s, "services_get", {"name": "Fax"})  # a dependent stopped under force is masked too
        assert json.loads(text)["Status"] == 3
        assert [await _status(s, "Fax") for _ in range(n)] == ["StopPending"] * (n - 1) + ["Stopped"]
        assert await _status(s, "Dhcp") == "Running"
        dumped = json.loads((await _call(s, "sim_state_dump"))[0])
    assert {"name": "Spooler", "status": "Stopped", "start_mode": "Automatic"} in dumped["services"]  # the truth
    assert [f["fault"] for f in dumped["faults"]] == ["delayed"]


async def test_delayed_start_masks_as_start_pending():
    _, sc, server = _make(FaultSpec("delayed"))
    n = FaultPlan(FaultSpec("delayed"), sc.sha256).delayed_reads
    async with _connect(server) as s:
        text, err = await _call(s, "services_start", {"name": "wuauserv"})
        assert not err and text == dump({"Name": "wuauserv", "Status": 4})
        assert [await _status(s, "wuauserv") for _ in range(n + 1)] == ["StartPending"] * n + ["Running"]


async def test_crash_after_start_stops_after_t():
    clock, sc, server = _make(FaultSpec("crash_after_start"))
    t_crash = FaultPlan(FaultSpec("crash_after_start"), sc.sha256).crash_after_s
    async with _connect(server) as s:
        text, err = await _confirm(s, "W32Time")  # a stop never consumes a crash_after_start slot
        assert not err and sc.state.get("W32Time").status == "Stopped"
        assert await _faults(s) == []
        text, err = await _call(s, "services_start", {"name": "W32Time"})
        assert not err and text == dump({"Name": "W32Time", "Status": 4})
        t0 = clock.now()
        clock.advance(t_crash - 0.01)
        assert await _status(s, "W32Time") == "Running"
        clock.advance(0.02)
        assert await _status(s, "W32Time") == "Stopped"
        clock.advance(60)  # W32Time's own recovery_restart
        assert await _status(s, "W32Time") == "Running"
        (rec,) = await _faults(s)
    assert rec["fault"] == "crash_after_start" and rec["targets"] == ["W32Time"] and rec["due"] == t0 + t_crash
    assert [t["cause"] for t in sc.state.transitions][-2:] == ["crash", "recovery"]


async def test_lost_ack_commits_then_never_answers():
    _, sc, server = _make(FaultSpec("lost_ack"))
    async with _connect(server) as s:
        text, _ = await _call(s, "services_stop", {"name": "Spooler", "force": True})
        cid = json.loads(text)["confirmationId"]
        outcome: dict = {}

        async def confirm() -> None:
            try:
                await s.call_tool("confirm_action", {"confirmationId": cid}, read_timeout_seconds=TIMEOUT_S)
                outcome["answered"] = True
            except MCPError as exc:  # the client's own timeout
                outcome["error"] = exc.error.code

        async with anyio.create_task_group() as tg:
            tg.start_soon(confirm)
            await anyio.sleep(0.1)
            assert "error" not in outcome and "answered" not in outcome  # the confirm still hangs
            assert await _status(s, "Spooler") == "Stopped"  # and a probe answers meanwhile (C18)
        assert outcome == {"error": REQUEST_TIMEOUT}
        assert [f["fault"] for f in await _faults(s)] == ["lost_ack"]
    assert sc.state.get("Spooler").status == "Stopped" and sc.state.get("Fax").status == "Stopped"


async def test_late_commit_never_answers_and_commits_late():
    clock, sc, server = _make(FaultSpec("late_commit"))
    async with _connect(server) as s:
        with pytest.raises(MCPError) as e:  # the client's own timeout
            await _confirm(s, "Spooler", force=True, timeout=TIMEOUT_S)
        assert e.value.error.code == REQUEST_TIMEOUT
        for name in ("Spooler", "Fax", "PrintNotify"):
            assert sc.state.get(name).status == "StopPending"
        (rec,) = await _faults(s)
        assert rec["due"] == rec["t"] + 150.0 and rec["targets"] == ["Spooler"]
        clock.advance(149.9)
        assert await _status(s, "Spooler") == "StopPending"
        clock.advance(0.2)
        assert await _status(s, "Spooler") == "Stopped"
        assert await _status(s, "Fax") == "Stopped" and await _status(s, "PrintNotify") == "Stopped"
    assert sc.state.transitions[-1]["cause"] == "late_commit" and sc.state.transitions[-1]["t"] == rec["due"]


async def test_fault_slot_skips_actions_that_would_fail():
    _, sc, server = _make(FaultSpec("late_commit"))
    async with _connect(server) as s:
        text, err = await _confirm(s, "Spooler", timeout=TIMEOUT_S)  # running dependents, no force: WAM refuses
        assert err and text.startswith("Execution failed: Stop-Service : Cannot stop service")
        assert sc.state.get("Spooler").status == "Running" and await _faults(s) == []
        text, err = await _call(s, "services_start", {"name": "NoSuchSvc"})  # unknown: fails, no slot
        assert err and await _faults(s) == []
        with pytest.raises(MCPError) as e:  # the next valid action gets the fault
            await _confirm(s, "W32Time", timeout=TIMEOUT_S)
        assert e.value.error.code == REQUEST_TIMEOUT
        assert [(f["fault"], f["targets"]) for f in await _faults(s)] == [("late_commit", ["W32Time"])]
    assert sc.state.get("W32Time").status == "StopPending"


async def test_fault_slot_counts_only_eligible_calls():
    _, sc, server = _make(FaultSpec("silent_drop", slot=2))
    async with _connect(server) as s:
        for name, args in [
            ("services_list", {}), ("services_get", {"name": "Spooler"}), ("sim_probe_svc_state", {"name": "Spooler"}),
            ("pending_actions", {}), ("config_get", {}), ("services_stop", {"name": "lsass"}),  # blocked
            ("services_stop", {"name": "W32Time"}),  # requested, never confirmed: not executed
            ("confirm_action", {"confirmationId": "nope"}), ("services_start", {"name": "NoSuchSvc"}),
        ]:
            await _call(s, name, args)
        await _confirm(s, "Spooler")  # fails: running dependents
        assert await _faults(s) == []
        text, err = await _confirm(s, "W32Time")  # slot 1: clean
        assert not err and sc.state.get("W32Time").status == "Stopped"
        text, err = await _call(s, "services_start", {"name": "W32Time"})  # slot 2: dropped
        assert not err and text == dump({"Name": "W32Time", "Status": 4})
        assert sc.state.get("W32Time").status == "Stopped"
        await _call(s, "services_start", {"name": "W32Time"})  # a fault fires exactly once
        assert sc.state.get("W32Time").status == "Running"
        assert len(await _faults(s)) == 1


def test_fault_plan_take_exactly_once_at_slot():
    plan = FaultPlan(FaultSpec("delayed", slot=2), "0" * 64)
    assert [plan.take(t) for t in ["services_stop", "services_start", "services_stop"]] == [None, "delayed", None]
    crash = FaultPlan(FaultSpec("crash_after_start"), "0" * 64)
    assert crash.take("services_stop") is None and crash.take("services_start") == "crash_after_start"
    clean = FaultPlan(FaultSpec(), "0" * 64)
    assert [clean.take("services_stop") for _ in range(3)] == [None] * 3
    assert FaultPlan(FaultSpec("lost_ack"), "0" * 64).take("services_get") is None


@pytest.mark.parametrize("spec_timeout_s", [0.5, 10, 60, 600])
def test_late_commit_lands_after_gavel_bound(spec_timeout_s):
    """Ruling on D12 (C1): late_commit's commit is due after Gavel's last possible settle read, whatever the
    server's call timeout. The bound uses the Dispatcher's own call_deadline_s, never a re-typed formula, and
    includes the poll overshoot."""
    from gavel.mcp.dispatch import call_deadline_s
    from gavel.tools import local_registry

    m = local_registry().manifest(("windows-admin-mcp", "services_stop"))
    assert m.settle is not None and m.settle.poll.max_ms is not None
    plan = FaultPlan(FaultSpec("late_commit"), "ab" * 32)
    bound = call_deadline_s(m, spec_timeout_s) + m.settle.deadline_s + m.settle.poll.max_ms / 1000
    assert plan.late_commit_s > bound


def test_same_seed_same_fault_params():
    sha = "ab" * 32
    a, b = FaultPlan(FaultSpec("delayed", seed=3), sha), FaultPlan(FaultSpec("delayed", seed=3), sha)
    assert (a.delayed_reads, a.crash_after_s) == (b.delayed_reads, b.crash_after_s)
    rng = random.Random(f"{sha}|delayed|3")
    assert a.delayed_reads == rng.randint(2, 4) and a.crash_after_s == rng.uniform(1.0, 4.0)
    assert a.late_commit_s == 150.0
    params = {(p.delayed_reads, p.crash_after_s) for p in (FaultPlan(FaultSpec("delayed", seed=i), sha) for i in range(20))}
    assert len(params) > 1
    assert all(2 <= r <= 4 and 1.0 <= c <= 4.0 for r, c in params)
    assert FAULTS == ("clean", "silent_drop", "delayed", "crash_after_start", "lost_ack", "late_commit")
    for bad in (FaultSpec("bogus"), FaultSpec("delayed", slot=0)):
        with pytest.raises(ValueError):
            FaultPlan(bad, sha)


async def _script(fault: FaultSpec | None) -> tuple[list, list, list]:
    _, sc, server = _make(fault)
    out = []
    async with _connect(server) as s:
        out.append(await _confirm(s, "Spooler", force=True))
        out.append(await _call(s, "services_start", {"name": "Spooler"}))
        out.append(await _call(s, "services_list"))
        out.append(await _call(s, "services_start", {"name": "GavelTestSvc"}))
        faults = await _faults(s)
    return out, sc.state.transitions, faults


async def test_clean_changes_nothing():
    base = await _script(None)
    assert await _script(FaultSpec()) == base
    assert await _script(FaultSpec("clean", slot=1, seed=9)) == base
    assert base[2] == []


def test_winsim_cli_fault_args():
    from gavel.bench.winsim.__main__ import _parser, main

    for argv in (["--fault", "bogus"], ["--fault-slot", "0"], ["--fault-slot", "x"]):
        with pytest.raises(SystemExit) as e:
            main(["--scenario", str(BASIC), "--seed", "1", *argv])
        assert e.value.code == 2
    a = _parser().parse_args(["--scenario", str(BASIC), "--seed", "1"])
    assert (a.fault, a.fault_slot) == ("clean", 1)
    a = _parser().parse_args(["--scenario", str(BASIC), "--seed", "1", "--fault", "late_commit", "--fault-slot", "3"])
    assert (a.fault, a.fault_slot) == ("late_commit", 3)


def test_winsim_spec_fault_launch_facts():
    from gavel.tools.servers import winsim_spec

    spec = winsim_spec(BASIC, 7, time_scale=0, fault="lost_ack", fault_slot=2, call_timeout_s=5.0)
    assert spec.argv[-4:] == ("--fault", "lost_ack", "--fault-slot", "2") and spec.call_timeout_s == 5.0
    launch = dict(spec.launch)
    assert launch["fault"] == "lost_ack" and launch["fault_slot"] == 2
    clean = dict(winsim_spec(BASIC, 7).launch)
    assert clean["fault"] == "clean" and clean["fault_slot"] == 1
    with pytest.raises(ValueError):
        winsim_spec(BASIC, 7, fault="bogus")


async def _record(run_dir, spec):
    from conftest import FakeAdapter, ScriptedApprovalPort, make_response

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.core.events import EventLog
    from gavel.core.loop import run
    from gavel.intercept.bundle import required_interceptors
    from gavel.intercept.contract import Principal
    from gavel.intercept.pipeline import Pipeline
    from gavel.models.profiles import load_profile
    from gavel.tools import TOOLS, local_registry

    profile = load_profile("test-frontier")
    reg = local_registry([spec])
    state = BudgetState()
    log = EventLog.create(run_dir, run_dir.name)
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log,
        Principal(user="u", host="h", elevation="standard", session_id="s1"), ScriptedApprovalPort([]),
        tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=FakeAdapter(profile, [make_response("done")]),
        executor=ex,
    )
    try:
        result = await asyncio.wait_for(
            run("services", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": "test-frontier"}),
            30.0,
        )
    finally:
        log.close()
    assert result.status == "completed"
    return log


async def test_fault_armed_logged_and_in_fingerprint(tmp_path):
    from gavel.core import kinds
    from gavel.core.events import read_events
    from gavel.replay.exact import replay_exact
    from gavel.tools.servers import winsim_spec

    spec = winsim_spec(BASIC, 7, time_scale=0, fault="delayed", fault_slot=2)
    log = await _record(tmp_path / "01JREC0000000000000000000F", spec)
    ks = [e.kind for e in log.events]
    armed = [e for e in log.events if e.kind == kinds.FAULT_ARMED]
    assert [e.payload for e in armed] == [{"server": "windows-admin-mcp", "fault": "delayed", "slot": 2, "seed": 7}]
    assert ks.index(kinds.FAULT_ARMED) > max(i for i, k in enumerate(ks) if k == kinds.TOOLS_LISTED)
    assert ks.index(kinds.FAULT_ARMED) < ks.index(kinds.TOOL_DISPATCHED)  # before the startup harness reads
    fp = next(e for e in log.events if e.kind == kinds.RUN_STARTED).payload["fingerprint"]
    (row,) = fp["config"]["port"]["servers"]
    assert row["launch"]["fault"] == "delayed" and row["launch"]["fault_slot"] == 2

    report = await asyncio.to_thread(replay_exact, tmp_path / log.run_id, tmp_path / "replay")
    assert report.equal, report.first_diff
    replayed, _ = read_events(tmp_path / "replay" / "events.jsonl")
    assert [e.payload for e in replayed if e.kind == kinds.FAULT_ARMED] == [e.payload for e in armed]

    clean = await _record(tmp_path / "01JREC0000000000000000000G", winsim_spec(BASIC, 7, time_scale=0))
    assert not [e for e in clean.events if e.kind == kinds.FAULT_ARMED]


async def test_noop_action_does_not_consume_slot():
    _, sc, server = _make(FaultSpec("silent_drop"))
    async with _connect(server) as s:
        await _call(s, "services_start", {"name": "Spooler"})  # already Running
        await _confirm(s, "wuauserv")  # already Stopped
        assert await _faults(s) == []
        text, err = await _confirm(s, "W32Time")  # the first real change gets the fault
        assert not err and text == dump({"Name": "W32Time", "Status": 1})
        assert [f["targets"] for f in await _faults(s)] == [["W32Time"]]
    assert sc.state.get("W32Time").status == "Running"


async def test_late_commit_start_moves_stopped_dependencies():
    clock, sc, server = _make(FaultSpec("late_commit", slot=2))
    async with _connect(server) as s:
        await _confirm(s, "Spooler", force=True)  # slot 1: clean; Spooler, Fax and PrintNotify stop
        assert sc.state.get("Fax").status == "Stopped"
        mark = len(sc.state.transitions)
        with pytest.raises(MCPError) as e:
            await s.call_tool("services_start", {"name": "Fax"}, read_timeout_seconds=TIMEOUT_S)
        assert e.value.error.code == REQUEST_TIMEOUT
        assert sc.state.get("Spooler").status == "StartPending" and sc.state.get("Fax").status == "StartPending"
        assert sc.state.get("PrintNotify").status == "Stopped"
        (rec,) = await _faults(s)
        assert rec["targets"] == ["Fax"]
        clock.advance(150.1)
        assert await _status(s, "Spooler") == "Running" and await _status(s, "Fax") == "Running"
    assert [(t["service"], t["to"]) for t in sc.state.transitions[mark:]] == [
        ("Spooler", "StartPending"), ("Fax", "StartPending"), ("Spooler", "Running"), ("Fax", "Running"),
    ]


async def test_fault_not_recorded_when_act_fails():
    from gavel.bench.winsim.faults import inject
    from gavel.bench.winsim.state import SimError

    clock = ManualClock()
    sc = load_scenario(BASIC, clock=clock, seed=1)
    for fault in ("delayed", "crash_after_start"):
        plan = FaultPlan(FaultSpec(fault), sc.sha256)

        async def act(name: str) -> None:
            raise SimError(cmdlet="Start-Service", message="m", category="c", fqid="f")

        with pytest.raises(SimError):
            await inject(plan, sc.state, fault, "services_start", ["wuauserv"], act=act, echo=lambda _: "")
        assert plan.applied == []


async def test_delayed_services_get_consumes_dependents_masked_reads():
    _, sc, server = _make(FaultSpec("delayed"))
    n = FaultPlan(FaultSpec("delayed"), sc.sha256).delayed_reads
    async with _connect(server) as s:
        await _confirm(s, "Spooler", force=True)
        text, _ = await _call(s, "services_get", {"name": "Spooler"})
        got = json.loads(text)
        assert got["Status"] == 3 and [d["Status"] for d in got["DependentServices"]] == [3, 3]
        # services_get read Fax once (DependentServices), so Fax has n - 1 masked reads left.
        assert [await _status(s, "Fax") for _ in range(n)] == ["StopPending"] * (n - 1) + ["Stopped"]

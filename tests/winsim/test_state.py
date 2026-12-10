"""WinSim services state model (T9): all on ManualClock, no real time."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gavel.bench.winsim.clock import ManualClock, RealClock
from gavel.bench.winsim.state import Service, SimError, WinSimState, load_scenario

BASIC = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"


def _load(seed: int = 1):
    clock = ManualClock()
    return clock, load_scenario(BASIC, clock=clock, seed=seed)


def _seq(state, to=None):
    return [(t["service"], t["to"], t["cause"]) for t in state.transitions if to is None or t["to"] == to]


def test_start_passes_through_start_pending():
    _, sc = _load()
    asyncio.run(sc.state.start("wuauserv"))
    pend = [t for t in sc.state.transitions if t["service"] == "wuauserv"]
    assert [(t["from"], t["to"]) for t in pend] == [("Stopped", "StartPending"), ("StartPending", "Running")]
    assert pend[1]["t"] - pend[0]["t"] == sc.state.get("wuauserv").start_latency > 0
    assert sc.state.get("wuauserv").status == "Running"


def test_stop_with_running_dependents_without_force_raises():
    _, sc = _load()
    with pytest.raises(SimError) as ei:
        asyncio.run(sc.state.stop("Spooler", force=False))
    e = ei.value
    assert e.cmdlet == "Stop-Service"
    assert e.message == (
        "Cannot stop service 'Druckwarteschlange für café (Spooler)' because it has dependent services. "
        "It can only be stopped if the Force flag is set."
    )
    assert e.category == (
        "InvalidOperation: (System.ServiceProcess.ServiceController:ServiceController) "
        "[Stop-Service], ServiceCommandException"
    )
    assert e.fqid == "ServiceHasDependentServices,Microsoft.PowerShell.Commands.StopServiceCommand"
    assert sc.state.get("Spooler").status == "Running"


def test_force_stops_dependents_first():
    _, sc = _load()
    asyncio.run(sc.state.stop("spooler", force=True))
    stopped = [t["service"] for t in sc.state.transitions if t["to"] == "Stopped"]
    assert stopped == ["Fax", "PrintNotify", "Spooler"]


def test_crash_then_recovery_restart():
    clock, sc = _load()
    st = sc.state
    asyncio.run(st.start("GavelTestSvc"))
    t_run = clock.now()
    clock.advance(4.9)
    st.advance()
    assert st.get("GavelTestSvc").status == "Running"
    clock.advance(0.1)
    st.advance()
    assert st.get("GavelTestSvc").status == "Stopped"
    clock.advance(29.9)
    st.advance()
    assert st.get("GavelTestSvc").status == "Stopped"
    clock.advance(0.1)
    st.advance()
    assert st.get("GavelTestSvc").status == "Running"
    tail = [t for t in st.transitions if t["service"] == "GavelTestSvc"][-2:]
    assert [(t["to"], t["cause"], round(t["t"] - t_run, 6)) for t in tail] == [
        ("Stopped", "crash", 5.0),
        ("Running", "recovery", 35.0),
    ]


def test_manual_stop_cancels_pending_crash():
    clock, sc = _load()
    asyncio.run(sc.state.start("GavelTestSvc"))
    asyncio.run(sc.state.stop("GavelTestSvc", force=False))
    clock.advance(100)
    sc.state.advance()
    assert sc.state.get("GavelTestSvc").status == "Stopped"
    assert all(t["cause"] != "crash" for t in sc.state.transitions)


def test_same_seed_same_transitions_and_ids():
    def run(seed):
        clock, sc = _load(seed)
        asyncio.run(sc.state.start("GavelTestSvc"))
        clock.advance(60)
        sc.state.advance()
        return sc.state.transitions, [sc.state.new_confirmation_id() for _ in range(3)]

    assert run(7) == run(7)
    assert run(7)[1] != run(8)[1]
    cid = run(7)[1][0]
    import uuid

    assert str(uuid.UUID(cid)) == cid and uuid.UUID(cid).version == 4


def test_match_wildcards_case_insensitive():
    _, sc = _load()
    assert [s.name for s in sc.state.match("DN*")] == ["Dnscache"]
    assert [s.name for s in sc.state.match("*print*")] == ["PrintNotify"]
    assert [s.name for s in sc.state.match("w32tim?")] == ["W32Time"]
    assert [s.name for s in sc.state.match("fax")] == ["Fax"]
    assert sc.state.match("[a]*") == []
    names = [s.name for s in sc.state.match("*")]
    assert names == sorted(names) and len(names) == 10
    assert sc.state.get("SPOOLER").name == "Spooler" and sc.state.get("nope") is None


def test_dependents_derived_from_depends_on():
    _, sc = _load()
    assert sc.state.get("Spooler").dependents == ["Fax", "PrintNotify"]
    assert sc.state.get("Fax").dependents == []
    svcs = [Service(name="A", display_name="A"), Service(name="B", display_name="B", depends_on=["a"])]
    st = WinSimState(svcs, clock=ManualClock(), seed=0)
    assert st.get("A").dependents == ["B"]


def test_basic_scenario_values():
    _, sc = _load()
    g = sc.state.get("GavelTestSvc")
    assert (g.status, g.crash_after_start_p, g.crash_delay, g.recovery_restart) == ("Stopped", 1.0, 5.0, 30.0)
    assert sc.state.get("W32Time").recovery_restart == 60
    assert sc.state.get("Spooler").display_name == "Druckwarteschlange für café"
    assert sc.state.get("PrintNotify").display_name == 'Printer "Extensions" and Notifications'
    assert sc.definition_changes == [] and len(sc.sha256) == 64


def test_scenario_definition_changes_parsed(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text(
        "services:\n  - {name: A, display_name: A}\n"
        "definition_changes:\n  - {after_calls: 3, tool: services_list, description: changed}\n",
        encoding="utf-8",
    )
    sc = load_scenario(p, clock=ManualClock(), seed=0)
    assert [(d.after_calls, d.tool, d.description) for d in sc.definition_changes] == [(3, "services_list", "changed")]
    import hashlib

    assert sc.sha256 == hashlib.sha256(p.read_bytes()).hexdigest()


def test_clocks():
    c = ManualClock()
    asyncio.run(c.sleep(2.5))
    assert c.now() == 2.5
    asyncio.run(RealClock(0).sleep(100))  # time_scale 0 is instant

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


def test_start_auto_starts_stopped_dependencies_first():
    _, sc = _load()
    st = sc.state
    asyncio.run(st.stop("Spooler", force=True))
    n = len(st.transitions)
    asyncio.run(st.start("Fax"))
    assert st.get("Spooler").status == "Running" and st.get("Fax").status == "Running"
    new = [(t["service"], t["to"], t["cause"]) for t in st.transitions[n:]]
    assert new == [
        ("Spooler", "StartPending", "dependency"),
        ("Spooler", "Running", "dependency"),
        ("Fax", "StartPending", "start"),
        ("Fax", "Running", "start"),
    ]


def test_start_dependencies_recursive_and_disabled_fails():
    svcs = [
        Service(name="A", display_name="A", status="Stopped"),
        Service(name="B", display_name="B", status="Stopped", depends_on=["A"]),
        Service(name="C", display_name="C", status="Stopped", depends_on=["b"]),
        Service(name="D", display_name="D", status="Stopped", start_mode="Disabled"),
        Service(name="E", display_name="E", status="Stopped", depends_on=["D"]),
    ]
    st = WinSimState(svcs, clock=ManualClock(), seed=0)
    asyncio.run(st.start("C"))
    assert [t["service"] for t in st.transitions if t["to"] == "Running"] == ["A", "B", "C"]
    with pytest.raises(SimError) as ei:
        asyncio.run(st.start("E"))
    assert ei.value.cmdlet == "Start-Service" and "D" in ei.value.message
    assert st.get("E").status == "Stopped"


def test_crash_due_mid_stop_is_recorded_in_order():
    svcs = [
        Service(name="A", display_name="A", status="Stopped", crash_after_start_p=1.0, crash_delay=1.0),
        Service(name="B", display_name="B", stop_latency=3.0),
    ]
    st = WinSimState(svcs, clock=ManualClock(), seed=0)
    asyncio.run(st.start("A"))
    asyncio.run(st.stop("B", force=False))
    ts = [t["t"] for t in st.transitions]
    assert ts == sorted(ts)
    assert [(t["service"], t["to"]) for t in st.transitions][-2:] == [("A", "Stopped"), ("B", "Stopped")]


def test_unknown_service_raises_sim_error_with_name():
    _, sc = _load()
    for call in (lambda: sc.state.start("Nope"), lambda: sc.state.stop("Nope", force=False)):
        with pytest.raises(SimError) as ei:
            asyncio.run(call())
        assert ei.value.name == "Nope"


def test_dependency_cycles_and_unknown_dependencies_rejected_at_construction():
    def mk(*pairs):
        return [Service(name=n, display_name=n, depends_on=d) for n, d in pairs]

    with pytest.raises(ValueError, match="A -> B -> A"):
        WinSimState(mk(("A", ["B"]), ("B", ["A"])), clock=ManualClock(), seed=0)
    with pytest.raises(ValueError, match="A -> A"):
        WinSimState(mk(("A", ["a"])), clock=ManualClock(), seed=0)
    with pytest.raises(ValueError, match="Ghost"):
        WinSimState(mk(("A", ["Ghost"])), clock=ManualClock(), seed=0)
    WinSimState(mk(("A", []), ("B", ["A"]), ("C", ["A", "B"])), clock=ManualClock(), seed=0)  # a DAG loads


def test_error_text_names_the_raising_cmdlet_and_disabled_message_is_plain():
    st = WinSimState([Service(name="D", display_name="Dis", status="Stopped", start_mode="Disabled")], clock=ManualClock(), seed=0)
    with pytest.raises(SimError) as ei:
        asyncio.run(st.start("D"))
    assert ei.value.message == (
        "Service 'Dis (D)' cannot be started due to the following error: Cannot start service 'D' on computer '.'."
    )
    for cmdlet, call in (("Start-Service", lambda: st.start("X")), ("Stop-Service", lambda: st.stop("X", force=False))):
        with pytest.raises(SimError) as ei:
            asyncio.run(call())
        assert f"[{cmdlet}]" in ei.value.category and "(X:String)" in ei.value.category


def _scenario(tmp_path, body: str):
    p = tmp_path / "s.yaml"
    p.write_text(body, encoding="utf-8")
    return lambda: load_scenario(p, clock=ManualClock(), seed=0)


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("services: []\nextras: 1\n", "extras"),
        ("services:\n  - {name: A, display_name: A, colour: red}\n", "colour"),
        ("services:\n  - {name: A, display_name: A, dependents: [B]}\n", "dependents"),
        ("services:\n  - {display_name: A}\n", "name"),
        ("services:\n  - {name: A, display_name: A, crash_after_start_p: 1.5}\n", "crash_after_start_p"),
        ("services:\n  - {name: A, display_name: A, crash_after_start_p: -0.1}\n", "crash_after_start_p"),
        ("services:\n  - {name: A, display_name: A, start_latency: fast}\n", "start_latency"),
        ("services:\n  - {name: A, display_name: A, start_latency: .inf}\n", "start_latency"),
        ("services:\n  - {name: A, display_name: A, crash_delay: .nan}\n", "crash_delay"),
        ("services:\n  - {name: A, display_name: A, recovery_restart: .inf}\n", "recovery_restart"),
        ("services:\n  - {name: A, display_name: A, status: Paused}\n", "status"),
        ("services:\n  - {name: A, display_name: A, start_mode: Sometimes}\n", "start_mode"),
        ("services:\n  - {name: A, display_name: A}\n  - {name: a, display_name: B}\n", "duplicate"),
        ("services:\n  - {name: A, display_name: A, depends_on: B}\n", "depends_on"),
        ("services: {A: 1}\n", "services"),
        ("- 1\n", "mapping"),
        ("definition_changes:\n  - {after_calls: 0, tool: t, description: d}\n", "after_calls"),
        ("definition_changes:\n  - {after_calls: 1, tool: t, description: d, extra: 1}\n", "extra"),
        ("definition_changes:\n  - {after_calls: 1, tool: t}\n", "description"),
    ],
)
def test_load_scenario_strict(tmp_path, body, match):
    with pytest.raises(ValueError, match=match):
        _scenario(tmp_path, body)()


def test_load_scenario_accepts_all_fields(tmp_path):
    sc = _scenario(
        tmp_path,
        "services:\n"
        "  - {name: A, display_name: A, status: Stopped, start_mode: Disabled, delayed_auto: false, depends_on: [],\n"
        "     recovery_restart: null, start_latency: 1, stop_latency: 0.5, crash_after_start_p: 0, crash_delay: 2}\n",
    )()
    assert sc.state.get("a").start_mode == "Disabled"

"""WinSim services state model (T9): all on ManualClock, no real time."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gavel.bench.winsim.clock import ManualClock, RealClock
from gavel.bench.winsim.state import Service, SimError, WinSimState, load_scenario, sim_now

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


# --- the state file (M4b-1 D17, F22, P13) ---------------------------------------------------------------------


def test_state_file_round_trip(tmp_path):
    """Stop Spooler, save; a new WinSim on the file has it Stopped (Fax and PrintNotify too). A scenario with other
    services refuses the file. Pending confirmations are never saved."""
    path = tmp_path / "state.json"
    _, sc = _load()
    asyncio.run(sc.state.stop("Spooler", force=True))
    sc.state.save_state(path)
    assert not (tmp_path / "state.json.tmp").exists()  # written beside it, then os.replace
    _, again = _load()
    assert again.state.get("Spooler").status == "Running"
    again.state.load_state(path)
    assert [again.state.get(n).status for n in ("Spooler", "Fax", "PrintNotify", "W32Time")] == [
        "Stopped", "Stopped", "Stopped", "Running"]
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert set(doc) == {"format", "services", "pending", "generation", "seq", "clock_now", "saved_wall", "rate"}
    other = load_scenario(_write(tmp_path, "services:\n  - {name: Spooler, display_name: S}\n"), clock=ManualClock(),
                          seed=1)
    with pytest.raises(ValueError, match="services differ"):
        other.state.load_state(path)


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "other.yaml"
    p.write_text(body, encoding="utf-8")
    return p


class _RateOne(ManualClock):
    """A ManualClock that a state file records as moving with wall time (RealClock's rate), for the rate-1 case."""

    rate = 1.0


def _late_commit(path: Path, clock: ManualClock) -> dict:
    """At sim 100 (wall 5000) Spooler goes StopPending, its commit due at sim 130; saved."""
    sc = load_scenario(BASIC, clock=clock, seed=1)
    clock.advance(100.0)
    sc.state.begin_late(["Spooler"], "StopPending", "Stopped", due=130.0)
    sc.state.save_state(path, wall=lambda: 5000.0)
    return json.loads(path.read_text(encoding="utf-8"))


def _restarted(path: Path, wall: float):
    clock = ManualClock()
    sc = load_scenario(BASIC, clock=clock, seed=1)
    sc.state.load_state(path, wall=lambda: wall)
    sc.state.advance()
    return clock, sc


def test_pending_deadline_survives_a_restart(tmp_path):
    """P13: the deadline is saved with clock_now, saved_wall and the clock's rate (sim s per wall s). A restarted
    WinSim primes its clock to clock_now + (now_wall - saved_wall) * rate, so the downtime counts at rate 1 and does
    not at rate 0 (a ManualClock never moves with wall time)."""
    path = tmp_path / "state.json"
    doc = _late_commit(path, _RateOne())
    assert (doc["clock_now"], doc["saved_wall"], doc["rate"]) == (100.0, 5000.0, 1.0)
    assert [(p["kind"], p["service"], p["due"], p["to"]) for p in doc["pending"]] == [
        ("commit", "Spooler", 130.0, "Stopped")]
    clock, sc = _restarted(path, 5020.0)  # 20 s of downtime: sim 120, still pending
    assert clock.now() == 120.0 == sim_now(doc, 5020.0) and sc.state.read_status("Spooler") == "StopPending"
    clock.advance(sim_now(doc, 5030.0) - clock.now())
    sc.state.advance()
    assert sc.state.read_status("Spooler") == "Stopped"
    clock, sc = _restarted(path, 5031.0)  # restarted after the deadline: committed at once
    assert clock.now() == 131.0 and sc.state.read_status("Spooler") == "Stopped"
    frozen = _late_commit(path, ManualClock())  # rate 0: wall time does not move the sim
    assert frozen["rate"] == 0.0
    clock, sc = _restarted(path, 9000.0)
    assert clock.now() == 100.0 == sim_now(frozen, 9000.0) and sc.state.read_status("Spooler") == "StopPending"
    clock.advance(30.0)
    sc.state.advance()
    assert sc.state.read_status("Spooler") == "Stopped"
    assert (RealClock(0).rate, RealClock(5).rate, ManualClock().rate) == (1.0, 1.0, 0.0)


def test_real_clock_prime():
    c = RealClock(0)
    c.prime(250.0)
    assert 250.0 <= c.now() < 260.0


def _locked(lock: Path) -> bool:
    """Whether another process holds the owner lock (msvcrt on Windows, fcntl elsewhere)."""
    with open(lock, "a+b") as f:
        f.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            return True
    return False


def _until(cond, limit_s: float) -> bool:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_state_file_lock_held_while_running(tmp_path):
    """D17: while WinSim runs, <state-file>.lock cannot be taken; within 10 s of its stdin closing it can. A second
    WinSim on the same file refuses to start."""
    state = tmp_path / "state.json"
    lock = tmp_path / "state.json.lock"
    argv = [sys.executable, "-m", "gavel.bench.winsim", "--scenario", str(BASIC), "--seed", "1", "--time-scale", "0",
            "--state-file", str(state)]
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert _until(lambda: state.exists() and lock.exists() and _locked(lock), 30), "WinSim never took the lock"
        second = subprocess.run(argv, check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert second.returncode != 0 and b"in use" in second.stderr
        assert proc.stdin is not None
        proc.stdin.close()
        assert _until(lambda: not _locked(lock), 10), "the lock outlived WinSim's stdin"
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_winsim_fingerprint_unchanged_without_state_file(tmp_path):
    """F22: no state file, no launch fact: the fingerprint is the M4a one, byte for byte. With one it gains only
    state_file (16 hex, no path); argv gains --state-file."""
    import hashlib

    from gavel.core.canon import canonical
    from gavel.tools.servers import winsim_spec

    sha = hashlib.sha256(BASIC.read_bytes()).hexdigest()
    m4a = {"name": "windows-admin-mcp", "impl": "winsim", "package": "gavel.bench.winsim", "commit": None,
           "launch": {"module": "gavel.bench.winsim", "seed": 7, "time_scale": 0, "require_confirmation": True,
                      "scenario_sha256": sha, "fault": "clean", "fault_slot": 1}}
    plain = winsim_spec(BASIC, 7, time_scale=0)
    assert canonical(plain.fingerprint()) == canonical(m4a) and "--state-file" not in plain.argv
    with_file = winsim_spec(BASIC, 7, time_scale=0, state_file=tmp_path / "s.json")
    fp = with_file.fingerprint()
    assert set(fp["launch"]) - set(m4a["launch"]) == {"state_file"}
    assert {k: v for k, v in fp["launch"].items() if k != "state_file"} == m4a["launch"]
    assert re.fullmatch(r"[0-9a-f]{16}", fp["launch"]["state_file"])
    assert str(tmp_path) not in json.dumps(fp)
    assert with_file.argv[-2:] == ("--state-file", str(tmp_path / "s.json"))


def test_bad_state_file_names_the_state_file(tmp_path):
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    argv = [sys.executable, "-m", "gavel.bench.winsim", "--scenario", str(BASIC), "--seed", "1", "--state-file", str(state)]
    done = subprocess.run(argv, check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert done.returncode != 0
    assert f"state file {state}".encode() in done.stderr and b"scenario" not in done.stderr.split(b"error:")[-1]


def test_winsim_owner_lock_unlocks_before_close(tmp_path, monkeypatch):
    """Final review M5: WinSim's state-file lock releases byte 0 explicitly before its handle closes (on Windows,
    closing alone leaves the release to the OS, later), so a revert right after a WinSim exits is not refused."""
    from gavel.bench.winsim.__main__ import owner_lock

    seen: list[object] = []
    if sys.platform == "win32":
        import msvcrt

        real = msvcrt.locking

        def locking(fd, mode, n):
            seen.append(mode)
            return real(fd, mode, n)

        monkeypatch.setattr(msvcrt, "locking", locking)
        want = [msvcrt.LK_NBLCK, msvcrt.LK_UNLCK]
    else:
        import fcntl

        real = fcntl.flock

        def flock(fd, op):
            seen.append(op)
            return real(fd, op)

        monkeypatch.setattr(fcntl, "flock", flock)
        want = [fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN]
    with owner_lock(tmp_path / "s.json") as f:
        assert seen == want[:1]
        handle = f
    assert seen == want and handle.closed


def test_sim_now_never_goes_back_before_the_saved_clock():
    """Final review M11: a wall clock behind the file's saved_wall (a clock step back, another machine) never puts
    WinSim time before the clock_now it saved, so a pending deadline already reached stays reached."""
    from gavel.bench.winsim.state import sim_now

    doc = {"clock_now": 100.0, "saved_wall": 1000.0, "rate": 2.0}
    assert sim_now(doc, 1010.0) == 120.0
    assert sim_now(doc, 900.0) == 100.0

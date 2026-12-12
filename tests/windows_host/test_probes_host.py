"""The real probes on this machine, under PowerShell 5.1 and 7 (M4a Task 2). Read-only: the only process
started and stopped is the non-ASCII test's own child (C15(b))."""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from gavel.verify.normalise import START_TYPE_NAMES, STATUS_NAMES, TASK_STATE_NAMES
from gavel.windows.probes import WindowsProbeError, run_probe
from gavel.windows.ps import run

pytestmark = pytest.mark.windows_host

SCRIPTS = Path(__file__).parent / "scripts"
NON_ASCII_ARG = "Ünïcødé ✓ 服务"


def _read(script_id: str, shell: dict) -> list:
    r = run(script_id, {}, timeout_s=60, scripts_root=SCRIPTS, **shell)
    assert r.fault is None, r
    return r.value


def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s)  # 'o' format: seven fractional digits and Z (Python reads both)


@pytest.mark.parametrize("svc", ["EventLog", "RpcSs", "Winmgmt"])
def test_service_probes(shell, svc):
    state = run_probe("svc_state", {"name": svc}, **shell)
    assert state["name"].lower() == svc.lower() and state["status"] in STATUS_NAMES
    config = run_probe("svc_config", {"name": svc}, **shell)
    assert config["start_mode"] in START_TYPE_NAMES and isinstance(config["delayed_auto"], bool)
    assert config["path_name"] and isinstance(config["depends_on"], list)
    recovery = run_probe("svc_recovery", {"name": svc}, **shell)
    assert isinstance(recovery["actions"], list) and isinstance(recovery["reset_s"], int)
    assert isinstance(run_probe("svc_triggers", {"name": svc}, **shell), list)
    t0 = (datetime.now(UTC) - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    assert isinstance(run_probe("svc_events_since", {"name": svc, "t0": t0, "ids": "7031,7034,7036"}, **shell), list)


def test_winmgmt_depends_on_rpcss_and_eventlog_restarts(shell):
    assert [d.lower() for d in run_probe("svc_config", {"name": "Winmgmt"}, **shell)["depends_on"]] == ["rpcss"]
    actions = run_probe("svc_recovery", {"name": "EventLog"}, **shell)["actions"]
    assert actions and actions[0]["type"] == "restart" and actions[0]["delay_ms"] > 0


def test_triggers_decode_from_registry(shell):
    triggers = run_probe("svc_triggers", {"name": "W32Time"}, **shell)
    if not triggers:
        pytest.skip("W32Time has no triggers on this machine")
    for t in triggers:
        assert t["action"] in ("start", "stop") and len(t["subtype"]) == 36


def test_dependents_never_silently_empty(shell):
    """.NET swallows an access-denied DependentServices in property access; the probe must fail, not say []."""
    assert any(d["name"].lower() == "wecsvc" for d in run_probe("svc_dependents", {"name": "EventLog"}, **shell))
    try:
        dependents = run_probe("svc_dependents", {"name": "RpcSs"}, **shell)
    except WindowsProbeError as e:
        assert e.fault == "script_error"
    else:
        assert dependents  # elevated readers see RpcSs's many dependents


def test_events_since_matches_display_name(shell):
    events = _read("latest_scm_event", shell)
    if not events:
        pytest.skip("no Service Control Manager 7040 event in the System log")
    (latest,) = events
    at = _iso(latest["time"])
    t0 = (at - timedelta(seconds=1)).isoformat()
    got = run_probe("svc_events_since", {"name": latest["service"], "t0": t0, "ids": "7040"}, **shell)
    assert got and got[-1]["time"] == latest["time"]
    assert all(e["id"] == 7040 and e["state"] is None and _iso(e["time"]) >= at - timedelta(seconds=1) for e in got)
    after = (at + timedelta(milliseconds=1)).isoformat()  # UTC with an offset, the other accepted form
    assert run_probe("svc_events_since", {"name": latest["service"], "t0": after, "ids": "7040"}, **shell) == []


@pytest.mark.parametrize("probe", ["svc_state", "svc_config", "svc_recovery", "svc_dependents", "svc_triggers"])
def test_missing_service_is_not_found(shell, probe):
    with pytest.raises(WindowsProbeError) as e:
        run_probe(probe, {"name": "gavel-no-such-svc"}, **shell)
    assert e.value.fault == "not_found"


def test_task_probes_on_first_existing_task(shell):
    (first,) = _read("first_task", shell)
    args = {"path": first["path"], "task": first["task"]}
    assert run_probe("task_exists", args, **shell) is True
    assert run_probe("task_export_xml", args, **shell)["xml"].startswith("<?xml")
    info = run_probe("task_info", args, **shell)
    assert info["state"] in TASK_STATE_NAMES and isinstance(info["last_result"], int)
    assert isinstance(run_probe("task_running_instances", args, **shell), list)


def test_missing_task(shell):
    args = {"path": "\\gavel-none\\", "task": "gavel-no-such-task-m4a"}
    assert run_probe("task_exists", args, **shell) is False
    assert run_probe("task_exists", {"path": "\\", "task": "gavel-no-such-task-m4a"}, **shell) is False
    for probe in ("task_export_xml", "task_info"):
        with pytest.raises(WindowsProbeError) as e:
            run_probe(probe, args, **shell)
        assert e.value.fault == "not_found"
    assert run_probe("task_running_instances", args, **shell) == []


def test_proc_probes_on_system_and_missing(shell):
    (system,) = run_probe("proc_snapshot", {"target": "pid:4"}, **shell)
    assert system["pid"] == 4 and system["owner"] is None  # another user's process: no owner for a standard user
    assert run_probe("proc_snapshot", {"target": "pid:4294967295"}, **shell) == []
    assert run_probe("proc_alive", {"pid": "4294967295", "start_time": "2026-01-01T00:00:00Z"}, **shell) is False


def test_non_ascii_child_process(shell, tmp_path):
    """C15(b), probe half: the test's own child, started from a non-ASCII cwd with a non-ASCII argument."""
    cwd = tmp_path / "gavel-ünï-✓"
    cwd.mkdir()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", NON_ASCII_ARG], cwd=cwd,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        (p,) = run_probe("proc_snapshot", {"target": f"pid:{child.pid}"}, **shell)
        assert NON_ASCII_ARG in p["cmdline"] and p["pid"] == child.pid
        assert p["owner"] and p["path"] and p["start_time"].endswith("Z")
        assert run_probe("proc_alive", {"pid": str(child.pid), "start_time": p["start_time"]}, **shell) is True
        earlier = (_iso(p["start_time"]) - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        assert run_probe("proc_alive", {"pid": str(child.pid), "start_time": earlier}, **shell) is False
        by_name = run_probe("proc_snapshot", {"target": "name:" + Path(p["path"]).stem}, **shell)
        assert any(q["pid"] == child.pid for q in by_name)
    finally:
        child.terminate()
        child.wait()


def _dump(shell: dict) -> dict:
    (tables,) = _read("enum_tables", shell)
    return {k: {int(n): name for n, name in v.items()} for k, v in tables.items()}


def test_enum_tables_match_dotnet(shell):
    assert _dump(shell) == {"status": dict(enumerate(STATUS_NAMES, 1)), "start": dict(enumerate(START_TYPE_NAMES)),
                            "task": dict(enumerate(TASK_STATE_NAMES))}

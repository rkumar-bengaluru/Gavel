"""The real probes on this machine, under PowerShell 5.1 and 7 (M4a Task 2). Read-only: the only process
started and stopped is the non-ASCII test's own child (C15(b))."""

from __future__ import annotations

import os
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


def test_events_since_matches_the_key_name_in_binary_data(shell):
    """The newest service event that carries binary data, found by display name in a test script; the probe
    must find it by the key name decoded from the binary data (no localised text), within both time bounds."""
    events = _read("latest_scm_event", shell)
    if not events:
        pytest.skip("no Service Control Manager 7000/7023/7024/7031/7034 event for an installed service")
    (latest,) = events
    at = _iso(latest["time"])
    ids = str(latest["id"])
    t0 = (at - timedelta(seconds=1)).isoformat()
    got = run_probe("svc_events_since", {"name": latest["service"], "t0": t0, "ids": ids}, **shell)
    assert got and got[-1] == {"id": latest["id"], "time": latest["time"], "state": None}
    assert all(_iso(e["time"]) >= at - timedelta(seconds=1) for e in got)
    after = (at + timedelta(milliseconds=1)).isoformat()  # UTC with an offset, the other accepted form
    assert run_probe("svc_events_since", {"name": latest["service"], "t0": after, "ids": ids}, **shell) == []


def test_events_since_before_the_log_starts_fails(shell):
    """A t0 older than the System log's oldest record cannot be answered: [] would claim no events."""
    with pytest.raises(WindowsProbeError) as e:
        run_probe("svc_events_since", {"name": "EventLog", "t0": "2000-01-01T00:00:00Z", "ids": "7031"}, **shell)
    assert e.value.fault == "script_error"


def test_lsm_config_comes_from_the_registry(shell):
    """Win32_Service gives a standard user null PathName and StartName for LSM; the registry has both."""
    config = run_probe("svc_config", {"name": "LSM"}, **shell)
    assert config["path_name"].lower().startswith("%systemroot%\\system32\\svchost.exe")
    assert config["start_name"] == "LocalSystem"


def test_never_run_task_has_no_last_run(shell):
    tasks = _read("never_run_task", shell)
    if not tasks:
        pytest.skip("no never-run task (last result 267011) on this machine")
    (task,) = tasks
    info = run_probe("task_info", {"path": task["path"], "task": task["task"]}, **shell)
    assert info["last_result"] == 267011 and info["last_run"] is None


def test_task_info_next_run_sentinel(shell):
    """F25: a task with no next run reads next_run null, never a 1999 sentinel. Read-only: the first visible task
    whose NextRunTime is empty or before 2000. The script changes only if this fails."""
    found = _read("no_next_run_task", shell)
    if not found:
        pytest.skip("none found: M4b-2")
    (task,) = found
    info = run_probe("task_info", {"path": task["path"], "task": task["task"]}, **shell)
    assert info["next_run"] is None, f"next_run: {info['next_run']!r}"


def test_task_hidden_from_this_user_reads_as_missing(shell):
    """Task Scheduler answers 0x80070003 for a folder a standard user may not read (UpdateOrchestrator exists:
    its directory is listed under System32/Tasks), so task_exists is False there. Documented limit."""
    folder = Path(os.environ["SystemRoot"]) / "System32" / "Tasks" / "Microsoft" / "Windows" / "UpdateOrchestrator"
    if not (folder / "Schedule Scan").exists():
        pytest.skip("no UpdateOrchestrator Schedule Scan task here")
    args = {"path": "\\Microsoft\\Windows\\UpdateOrchestrator\\", "task": "Schedule Scan"}
    assert run_probe("task_exists", args, **shell) is False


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
    """C15(b), probe half: the test's own child, started from a non-ASCII cwd with a non-ASCII argument. The
    command line must come back exactly; proc_snapshot has no cwd field, so the cwd half is not asserted."""
    cwd = tmp_path / "gavel-ünï-✓"
    cwd.mkdir()
    argv = [sys.executable, "-c", "import time; time.sleep(60)", NON_ASCII_ARG]
    child = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        (p,) = run_probe("proc_snapshot", {"target": f"pid:{child.pid}"}, **shell)
        assert p["cmdline"] == subprocess.list2cmdline(argv) and p["pid"] == child.pid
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


def test_host_info_elevated_is_a_bool_and_matches_an_independent_read(shell):
    """M4b-1 D25, P15: the probe's `elevated` is a bool and agrees with shell32 IsUserAnAdmin, read in this process.
    It asserts no machine state: Gavel's tests run non-elevated by the task's stop rule, not by this test."""
    import ctypes

    from gavel.windows.probes import run_host_info

    value = run_host_info(**shell)["elevated"]
    assert isinstance(value, bool)
    assert value == bool(ctypes.windll.shell32.IsUserAnAdmin())

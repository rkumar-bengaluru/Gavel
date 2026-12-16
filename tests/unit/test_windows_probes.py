"""The real probes (design 5.3, M4a Task 2) with the PowerShell runner faked: arguments, shapes, faults."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from gavel.verify.normalise import TASK_STATE_NAMES, task_state_name
from gavel.windows import probes
from gavel.windows.probes import HOST_INFO, PROBES, WindowsProbeError, run_host_info, run_probe
from gavel.windows.ps import SCRIPTS_ROOT, PsResult

ARGS = {
    "svc_state": {"name": "EventLog"},
    "svc_config": {"name": "EventLog"},
    "svc_dependents": {"name": "EventLog"},
    "svc_events_since": {"name": "EventLog", "t0": "2026-12-12T00:00:00.0000000Z", "ids": "7031,7034,7036"},
    "svc_recovery": {"name": "EventLog"},
    "svc_triggers": {"name": "W32Time"},
    "task_running_instances": {"path": "\\Microsoft\\Windows\\", "task": "T"},
    "task_exists": {"path": "\\", "task": "T"},
    "task_export_xml": {"path": "\\", "task": "T"},
    "task_info": {"path": "\\", "task": "T"},
    "proc_snapshot": {"target": "pid:4"},
    "proc_alive": {"pid": "4", "start_time": "2026-12-08T05:31:46.5000000Z"},
    "svc_inventory": {},
}
T = "2026-12-12T18:30:20.8149790Z"


def _hex(text: str) -> str:
    """An SCM event's binary data as the event XML gives it: UTF-16LE, NUL-terminated, upper-case hex."""
    return (text + "\0").encode("utf-16-le").hex().upper()


def _events(*events: dict) -> dict:
    return {"service": "x", "events": list(events)}


EXPECTED = {"svc_events_since": [{"id": 7036, "time": T, "state": "Running"}, {"id": 7031, "time": T, "state": None}]}
GOOD = {
    "svc_state": [{"name": "EventLog", "status": "Running"}],
    "svc_config": [{"name": "EventLog", "start_mode": "Automatic", "delayed_auto": False, "start_name": "LocalSystem",
                    "path_name": "svchost.exe", "depends_on": []}],
    "svc_dependents": [{"name": "Wecsvc", "status": "Stopped"}],
    "svc_events_since": [{"service": "wuauserv", "events": [
        {"id": 7036, "time": T, "data": _hex("wuauserv/4")}, {"id": 7031, "time": T, "data": _hex("WUAUSERV")},
        {"id": 7036, "time": T, "data": _hex("other/1")}]}],
    "svc_recovery": [{"actions": [{"type": "restart", "delay_ms": 60000}], "reset_s": 86400,
                      "non_crash_failures": True}],
    "svc_triggers": [{"type": "domain_join", "action": "start", "subtype": "1ce20aba-9851-4421-9430-1ddeb766e809"}],
    "task_running_instances": [{"instance_guid": "{A}", "current_action": "x.exe", "engine_pid": 12}],
    "task_exists": [True],
    "task_export_xml": [{"xml": "<?xml version=\"1.0\"?><Task/>"}],
    "task_info": [{"state": "Ready", "last_run": T, "last_result": 0, "next_run": None}],
    "proc_snapshot": [{"pid": 4, "name": "System", "path": None, "cmdline": None, "start_time": T, "parent_pid": 0,
                       "owner": None}],
    "proc_alive": [False],
    "svc_inventory": [{"name": "EventLog", "display_name": "Windows Event Log", "status": "Running"},
                      {"name": "Spooler", "display_name": "Print Spooler", "status": "Stopped"}],
}


@pytest.fixture
def fake(monkeypatch):
    calls: list[tuple] = []
    box = {"result": PsResult([], None, None, "", 0)}

    def run(script_id, params, *, timeout_s, shell="powershell", pwsh_path=None, scripts_root=None):
        calls.append((script_id, dict(params), timeout_s, shell, pwsh_path, scripts_root))
        return box["result"]

    monkeypatch.setattr(probes, "run", run)

    def set_value(value):
        box["result"] = PsResult(value, None, None, "", 0)

    def set_fault(fault, error=None):
        box["result"] = PsResult(None, fault, error, "", 1)

    return calls, set_value, set_fault


def test_probes_are_the_twelve_of_5_3():
    assert set(PROBES) == set(ARGS) == set(GOOD)
    for name, spec in PROBES.items():
        assert spec.script == name and (SCRIPTS_ROOT / f"{name}.ps1").is_file()
        assert set(spec.args) == set(ARGS[name])


@pytest.mark.parametrize("probe", sorted(GOOD))
def test_good_values_pass_and_unwrap(fake, probe):
    calls, set_value, _ = fake
    set_value(GOOD[probe])
    got = run_probe(probe, ARGS[probe], shell="pwsh", pwsh_path=r"C:\p\pwsh.exe", timeout_s=7)
    assert got == EXPECTED.get(probe, GOOD[probe][0] if PROBES[probe].one else GOOD[probe])
    assert calls == [(probe, ARGS[probe], 7, "pwsh", r"C:\p\pwsh.exe", None)]


@pytest.mark.parametrize("probe,raw", [
    ("svc_state", []), ("svc_state", [{"name": "X"}]), ("task_exists", ["yes"]),
    ("svc_dependents", {"name": "X"}),
    ("svc_state", [{"name": "X", "status": "Running"}, {"name": "Y", "status": "Running"}]),
    ("svc_state", [{"name": "X", "status": 4}]),
    ("svc_state", [{"name": "", "status": "Running"}]),
    ("svc_config", [{**GOOD["svc_config"][0], "start_mode": "Auto"}]),
    ("svc_config", [{**GOOD["svc_config"][0], "depends_on": "RpcSs"}]),
    ("svc_config", [{**GOOD["svc_config"][0], "delayed_auto": 1}]),
    ("svc_dependents", [{"name": "X"}]),
    ("svc_events_since", [{"id": 7036, "time": T, "state": None}]),
    ("svc_events_since", [_events({"id": "7036", "time": T, "data": _hex("x/4")})]),
    ("svc_events_since", [_events({"id": 7036, "time": None, "data": _hex("x/4")})]),
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": None})]),
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": ""})]),
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": "4100"})]),  # no NUL terminator
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": "41000"})]),  # odd hex
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": "00D800000000"})]),  # lone surrogate
    ("svc_events_since", [_events({"id": 7036, "time": T, "data": _hex("x/9")})]),  # no such status code
    ("svc_events_since", [_events({"id": 7036, "time": T, "data": _hex("x")})]),  # 7036 without /N
    ("svc_events_since", [_events({"id": 7036, "time": T, "data": _hex("x/")})]),
    ("svc_events_since", [_events({"id": 7031, "time": T, "data": _hex("x/4")})]),  # only 7036 carries /N
    ("svc_events_since", [{"service": "", "events": []}]),
    ("svc_events_since", [{"service": "x", "events": [], "extra": 1}]),
    ("svc_config", [{**GOOD["svc_config"][0], "path_name": None}]),
    ("svc_config", [{**GOOD["svc_config"][0], "path_name": ""}]),
    ("svc_recovery", [{"actions": [{"type": "restart"}], "reset_s": 0, "non_crash_failures": False}]),
    ("svc_recovery", [{"actions": [], "reset_s": 0, "non_crash_failures": 0}]),
    ("svc_triggers", [{"type": "domain_join", "action": "begin", "subtype": "x"}]),
    ("task_running_instances", [{"instance_guid": "{A}", "current_action": "x", "engine_pid": "12"}]),
    ("task_exists", [True, True]), ("task_exists", [1]),
    ("task_export_xml", [{"xml": 5}]),
    ("task_info", [{"state": 3, "last_run": None, "last_result": 0, "next_run": None}]),
    ("task_info", [{"state": "Ready", "last_run": None, "last_result": None, "next_run": None}]),
    ("proc_snapshot", [{**GOOD["proc_snapshot"][0], "pid": None}]),
    ("proc_snapshot", [{**GOOD["proc_snapshot"][0], "start_time": 5}]),
    ("proc_alive", ["true"]),
    ("svc_state", [{"name": "X", "status": "Running", "extra": 1}]),
])
def test_probe_shapes_reject(fake, probe, raw):
    _, set_value, _ = fake
    set_value(raw)
    with pytest.raises(WindowsProbeError) as e:
        run_probe(probe, ARGS[probe], shell="powershell")
    assert e.value.name == probe and e.value.fault == "bad_shape"


@pytest.mark.parametrize("probe,args", [
    ("svc_state", {"name": "a;b"}), ("svc_state", {"name": "Spöoler"}), ("svc_state", {"name": "Spooler\n"}),
    ("svc_state", {"name": "*"}), ("svc_state", {"name": ""}), ("svc_state", {"name": "x" * 257}),
    ("svc_state", {}), ("svc_state", {"name": "a", "extra": "b"}), ("svc_state", {"name": 5}),
    ("task_exists", {"path": "Microsoft", "task": "T"}), ("task_exists", {"path": "\\", "task": "a*"}),
    ("task_exists", {"path": "\\a/b\\", "task": "T"}), ("task_exists", {"path": "\\a\\", "task": ""}),
    ("proc_snapshot", {"target": "pid:1;2"}), ("proc_snapshot", {"target": "4"}),
    ("proc_snapshot", {"target": "name:a b"}), ("proc_alive", {"pid": "-1", "start_time": T}),
    ("proc_alive", {"pid": "4", "start_time": "yesterday"}),
    ("svc_events_since", {"name": "EventLog", "t0": T, "ids": "7031,"}),
    ("svc_events_since", {"name": "EventLog", "t0": T, "ids": ",".join(["1"] * 11)}),
    ("svc_events_since", {"name": "EventLog", "t0": T, "ids": "٧٠٣٦"}),
    ("task_exists", {"path": "\\", "task": "a[1]"}), ("task_exists", {"path": "\\", "task": "a]"}),
    ("task_exists", {"path": "\\[x]\\", "task": "T"}), ("task_info", {"path": "\\", "task": "["}),
])
def test_bad_arg_never_reaches_powershell(fake, probe, args):
    calls, _, _ = fake
    with pytest.raises(WindowsProbeError) as e:
        run_probe(probe, args, shell="powershell")
    assert e.value.fault == "bad_arg" and calls == []


def test_unknown_probe_is_a_bad_arg(fake):
    calls, _, _ = fake
    with pytest.raises(WindowsProbeError) as e:
        run_probe("svc_stop", {"name": "x"}, shell="powershell")
    assert e.value.fault == "bad_arg" and calls == []


def test_patterns_use_ascii_fullmatch():
    for spec in PROBES.values():
        for pattern in spec.args.values():
            re.compile(pattern, re.ASCII)
    assert re.fullmatch(PROBES["task_exists"].args["path"], "\\Microsoft\\Windows\\", re.ASCII)
    assert re.fullmatch(PROBES["task_exists"].args["path"], "\\", re.ASCII)


@pytest.mark.parametrize("fault", ["timeout", "blocked_on_input", "not_found", "script_error", "bad_output",
                                   "unavailable"])
def test_runner_fault_passes_through(fake, fault):
    _, _, set_fault = fake
    set_fault(fault, {"type": "T", "id": "I", "message": "m"})
    with pytest.raises(WindowsProbeError) as e:
        run_probe("svc_state", {"name": "EventLog"}, shell="powershell")
    assert e.value.fault == fault and e.value.name == "svc_state"


VERBS = ("Set", "Start", "Stop", "Register", "Unregister", "Enable", "Disable", "Remove", "Restart", "Suspend",
         "Resume", "Clear", "Write", "Add", "Rename", "Move", "Copy", "Invoke-Expression", "Invoke-Command")


def test_scripts_are_read_only():
    """No state-changing verb in any shipped probe script. Invoke-CimMethod is allowed for GetOwner only, and
    New-Object only for the Schedule.Service COM object."""
    for name in [*PROBES, HOST_INFO.script]:
        text = (SCRIPTS_ROOT / f"{name}.ps1").read_text(encoding="utf-8")
        for verb in VERBS:
            assert re.search(rf"(?i)\b{re.escape(verb)}-[A-Za-z]", text) is None, (name, verb)
        for m in re.finditer(r"(?i)Invoke-CimMethod[^\r\n]*", text):
            assert "-MethodName GetOwner" in m.group(0), (name, m.group(0))
        for m in re.finditer(r"(?i)New-[A-Za-z]+[^\r\n]*", text):
            assert m.group(0).startswith("New-Object -ComObject Schedule.Service"), (name, m.group(0))
        assert re.search(r"(?i)\b(exit|Write-Host)\b|-ErrorAction\s+SilentlyContinue|\biex\b|\bsc(\.exe)?\s", text) is None, name
        for method in METHODS:
            assert re.search(method, text) is None, (name, method)


# State-changing .NET and COM methods (ServiceController, Process, RegistryKey, Task Scheduler, File, Environment),
# case-insensitive, called on an instance (`.Start(`) or statically (`[Process]::Start(`).
METHODS = (r"(?i)(\.|::)Stop\(", r"(?i)(\.|::)Start\(", r"(?i)(\.|::)Pause\(", r"(?i)(\.|::)Continue\(",
           r"(?i)(\.|::)Kill\(", r"(?i)SetValue", r"(?i)DeleteValue", r"(?i)DeleteSubKey", r"(?i)CreateSubKey",
           r"(?i)OpenSubKey\([^)\r\n]*\$true", r"(?i)(\.|::)Run\(", r"(?i)RegisterTaskDefinition", r"(?i)DeleteTask",
           r"(?i)(\.|::)RunEx\(", r"(?i)(\.|::)Delete\(", r"(?i)::(Move|Copy|Write\w*|Append\w*)\(",
           r"(?i)::SetEnvironmentVariable\(")


def test_svc_inventory_script_only_enumerates_services():
    """M6 D13: the one new script reads the service list and nothing else: no argument, and no cmdlet but
    Get-Service and the pipeline's own Sort-Object and ForEach-Object (the read-only scan above covers it too)."""
    assert PROBES["svc_inventory"].args == {} and PROBES["svc_inventory"].one is False
    text = (SCRIPTS_ROOT / "svc_inventory.ps1").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert set(re.findall(r"\b[A-Za-z]+-[A-Za-z]+\b", code)) == {"Get-Service", "Sort-Object", "ForEach-Object"}
    assert "Get-CimInstance" not in text and "Win32_" not in text and "$GavelParams" not in text


def test_read_only_scan_catches_state_changing_methods():
    hits = ["$s.Stop()", "$s.start()", "$p.Kill()", "$k.SetValue('a', 1)", "$k.OpenSubKey('x', $true)",
            "$k.CreateSubKey('x')", "$f.DeleteTask('t', 0)", "$f.RegisterTaskDefinition()", "$t.Run($null)",
            "[System.Diagnostics.Process]::Start('x')", "[System.IO.File]::Delete('x')",
            "[Microsoft.Win32.Registry]::SetValue('k', 'v', 1)", "[IO.Directory]::Delete('d', $true)",
            "[System.Diagnostics.Process]::GetProcessById(1).Kill()", "[Environment]::SetEnvironmentVariable('a', 'b')",
            "[System.IO.File]::WriteAllText('x', 'y')", "[System.IO.File]::Move('a', 'b')"]
    for text in hits:
        assert any(re.search(m, text) for m in METHODS), text
    for text in ("$k.OpenSubKey('TriggerInfo')", "$scheduler.Connect()", "$x.ToString('o')"):
        assert not any(re.search(m, text) for m in METHODS), text


def test_shipped_scripts_are_the_probes():
    shipped = {p.stem for p in Path(SCRIPTS_ROOT).glob("*.ps1")}
    assert shipped == set(PROBES) | {HOST_INFO.script}  # host_info: the host facts of Task 3, not a 5.3 probe


def test_host_info_shape(fake):
    calls, set_value, _ = fake
    set_value([{"ps_version": "5.1.26100.7462", "ps_edition": "Desktop", "os_build": 26300, "elevated": False}])
    assert run_host_info(shell="powershell") == {"ps_version": "5.1.26100.7462", "ps_edition": "Desktop",
                                                 "os_build": 26300, "elevated": False}
    assert calls[0][:2] == ("host_info", {})
    for bad in ([{"ps_version": "5.1", "ps_edition": "Desktop", "os_build": "26300", "elevated": False}],
                [{"ps_version": "", "ps_edition": "Desktop", "os_build": 1, "elevated": False}], [],
                [{"ps_version": "5.1"}], [{"ps_version": "5.1", "ps_edition": "Desktop", "os_build": 1}],
                [{"ps_version": "5.1", "ps_edition": "Desktop", "os_build": 1, "elevated": "yes"}]):
        set_value(bad)
        with pytest.raises(WindowsProbeError) as e:
            run_host_info(shell="powershell")
        assert e.value.fault == "bad_shape" and e.value.name == "host_info"


def test_scm_binary_decoder_on_synthetic_bytes():
    """7031/7034 carry the service key name, 7036 carries `ServiceName/N` with N the status code (documented;
    unverified on the dev box, which logs no 7036). Matching is case-insensitive on the key name."""
    raw = {"service": "Spooler", "events": [
        {"id": 7036, "time": T, "data": _hex("spooler/1")}, {"id": 7036, "time": T, "data": _hex("Spooler/4")},
        {"id": 7034, "time": T, "data": _hex("SPOOLER")}, {"id": 7036, "time": T, "data": _hex("Spooler2/4")},
        {"id": 7031, "time": T, "data": _hex("Spoole")}]}
    assert probes.scm_events(raw) == [{"id": 7036, "time": T, "state": "Stopped"},
                                      {"id": 7036, "time": T, "state": "Running"},
                                      {"id": 7034, "time": T, "state": None}]
    assert probes.scm_events({"service": "x", "events": []}) == []
    assert probes.scm_events({"service": "wuauserv", "events": [  # the documented example bytes
        {"id": 7036, "time": T, "data": "770075006100750073006500720076002F0034000000"}]})[0]["state"] == "Running"
    real_7031 = "6100630075006D006200720065006C006C0061006100670065006E0074000000"  # from this laptop's System log
    assert probes.scm_events({"service": "AcUmbrellaAgent", "events": [{"id": 7031, "time": T, "data": real_7031}]})


def test_task_state_names():
    assert TASK_STATE_NAMES == ("Unknown", "Disabled", "Queued", "Ready", "Running")
    assert [task_state_name(i) for i in range(5)] == list(TASK_STATE_NAMES)
    assert task_state_name("Ready") == "Ready"
    for bad in (5, -1, True, "ready", None, 3.0):
        with pytest.raises(ValueError):
            task_state_name(bad)

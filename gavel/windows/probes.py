"""The real read-only probes (design 5.3, M4a Task 2): fixed scripts in gavel/windows/scripts, typed results.

Every argument is matched against its pattern (`re.fullmatch`, `re.ASCII`) before PowerShell starts, and
every result is checked against its exact shape after; anything else is a `WindowsProbeError`, so a probe
that cannot prove its answer never returns one. The scripts only read: services through `Get-Service`,
`Win32_Service` and the service's registry key (C5), events through `Get-WinEvent`, tasks through the
ScheduledTasks cmdlets and `Schedule.Service` COM, processes through `Win32_Process` and its `GetOwner`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from gavel.verify.normalise import START_TYPE_NAMES, STATUS_NAMES, TASK_STATE_NAMES
from gavel.windows.ps import Shell, run

NAME = r"^[A-Za-z0-9_.\-]{1,256}$"
PATH = r'^\\([^\\/:*?"<>|]+\\)*$'
TASK = r'^[^\\/:*?"<>|]{1,238}$'
TARGET = r"^(pid:[0-9]{1,10}|name:[A-Za-z0-9_.\-]{1,128})$"
PID = r"^[0-9]{1,10}$"
TIME = r"^[0-9T:.\-+Z]{10,40}$"
IDS = r"^[0-9]{1,5}(,[0-9]{1,5}){0,9}$"

_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,7})?Z", re.ASCII)
RECOVERY_TYPES = ("none", "restart", "reboot", "run_command")  # SC_ACTION_TYPE 0..3


class WindowsProbeError(Exception):
    """A probe that did not run, or whose answer is not the shape it must have."""

    def __init__(self, name: str, fault: str, detail: str) -> None:
        super().__init__(f"probe {name}: {fault}: {detail}")
        self.name = name
        self.fault = fault  # "bad_arg", "bad_shape" or the runner's PsFault
        self.detail = detail


@dataclass(frozen=True)
class ProbeSpec:
    script: str
    args: Mapping[str, str]  # argument -> pattern, matched with re.fullmatch(..., re.ASCII)
    one: bool  # the script's array must hold exactly one element, which is returned unwrapped
    shape: Callable[[Any], bool]


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str(v: Any) -> bool:
    return isinstance(v, str) and v != ""


def _opt_str(v: Any) -> bool:
    return v is None or isinstance(v, str)


def _utc(v: Any) -> bool:
    return isinstance(v, str) and _UTC.fullmatch(v) is not None


def _opt_utc(v: Any) -> bool:
    return v is None or _utc(v)


def _record(**fields: Callable[[Any], bool]) -> Callable[[Any], bool]:
    """A dict with exactly these keys, each value passing its check."""
    return lambda v: isinstance(v, dict) and v.keys() == fields.keys() and all(f(v[k]) for k, f in fields.items())


def _list_of(check: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, list) and all(check(x) for x in v)


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


_status = _record(name=_str, status=lambda s: s in STATUS_NAMES)
_svc = {"name": NAME}
_task = {"path": PATH, "task": TASK}

PROBES: Mapping[str, ProbeSpec] = MappingProxyType({
    "svc_state": ProbeSpec("svc_state", _svc, True, _status),
    "svc_config": ProbeSpec("svc_config", _svc, True, _record(
        name=_str, start_mode=lambda s: s in START_TYPE_NAMES, delayed_auto=_bool, start_name=_opt_str,
        path_name=_opt_str, depends_on=_list_of(_str))),
    "svc_dependents": ProbeSpec("svc_dependents", _svc, False, _list_of(_status)),
    "svc_events_since": ProbeSpec("svc_events_since", {"name": NAME, "t0": TIME, "ids": IDS}, False,
                                  _list_of(_record(id=_int, time=_utc, state=_opt_str))),
    "svc_recovery": ProbeSpec("svc_recovery", _svc, True, _record(
        actions=_list_of(_record(type=lambda t: t in RECOVERY_TYPES, delay_ms=lambda d: _int(d) and d >= 0)),
        reset_s=lambda r: _int(r) and r >= 0, non_crash_failures=_bool)),
    "svc_triggers": ProbeSpec("svc_triggers", _svc, False, _list_of(_record(
        type=_str, action=lambda a: a in ("start", "stop"), subtype=_str))),
    "task_running_instances": ProbeSpec("task_running_instances", _task, False, _list_of(_record(
        instance_guid=_str, current_action=_opt_str, engine_pid=_int))),
    "task_exists": ProbeSpec("task_exists", _task, True, _bool),
    "task_export_xml": ProbeSpec("task_export_xml", _task, True, _record(xml=_str)),
    "task_info": ProbeSpec("task_info", _task, True, _record(
        state=lambda s: s in TASK_STATE_NAMES, last_run=_opt_utc, last_result=_int, next_run=_opt_utc)),
    "proc_snapshot": ProbeSpec("proc_snapshot", {"target": TARGET}, False, _list_of(_record(
        pid=_int, name=_str, path=_opt_str, cmdline=_opt_str, start_time=_opt_utc, parent_pid=_int,
        owner=_opt_str))),
    "proc_alive": ProbeSpec("proc_alive", {"pid": PID, "start_time": TIME}, True, _bool),
})


def _check_args(name: str, spec: ProbeSpec, args: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(args, Mapping) or set(args) != set(spec.args):
        got = sorted(args) if isinstance(args, Mapping) else type(args).__name__
        raise WindowsProbeError(name, "bad_arg", f"expected arguments {sorted(spec.args)}, got {got}")
    for key, pattern in spec.args.items():
        value = args[key]
        if not isinstance(value, str) or re.fullmatch(pattern, value, re.ASCII) is None:
            raise WindowsProbeError(name, "bad_arg", f"argument {key!r} does not match {pattern}")
    return dict(args)


def run_probe(
    name: str, args: Mapping[str, str], *, shell: Shell, pwsh_path: str | None = None, timeout_s: float = 30
) -> Any:
    """Run one probe of design 5.3 on this machine and return its checked, typed answer."""
    spec = PROBES.get(name) if isinstance(name, str) else None
    if spec is None:
        raise WindowsProbeError(str(name), "bad_arg", "no such probe")
    params = _check_args(name, spec, args)
    r = run(spec.script, params, timeout_s=timeout_s, shell=shell, pwsh_path=pwsh_path)
    if r.fault is not None:
        detail = f"{r.error['type']} {r.error['id']}" if r.error else r.stderr.strip()[-500:]
        raise WindowsProbeError(name, r.fault, detail)
    value = r.value
    if spec.one:
        if not isinstance(value, list) or len(value) != 1:
            raise WindowsProbeError(name, "bad_shape", f"expected one element, got {_count(value)}")
        value = value[0]
    if not spec.shape(value):
        raise WindowsProbeError(name, "bad_shape", "result does not have the probe's shape")
    return value


def _count(value: Any) -> str:
    return str(len(value)) if isinstance(value, list) else type(value).__name__

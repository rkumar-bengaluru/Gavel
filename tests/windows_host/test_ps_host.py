"""The PowerShell runner on the real machine, under both shells (M4a Task 1). Read-only: the only process
started and stopped is the timeout test's own child tree."""

from __future__ import annotations

import ctypes
import time
from pathlib import Path

import pytest

from gavel.windows.ps import run

pytestmark = pytest.mark.windows_host

SCRIPTS = Path(__file__).parent / "scripts"
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _alive(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def test_non_ascii_round_trip(shell):
    r = run("echo", {"s": "Ünïcødé ✓ 服务 Ω"}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert r.fault is None, r
    assert r.value == [{"s": "Ünïcødé ✓ 服务 Ω"}]


def test_read_host_is_blocked_on_input(shell):
    r = run("read_host", {}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert r.fault == "blocked_on_input", r
    assert r.value is None


@pytest.mark.parametrize("script_id", ["missing_service", "missing_task", "missing_path"])
def test_missing_objects_are_not_found(shell, script_id):
    """Read-only lookups of names that do not exist: classified from type and id, never localised text."""
    r = run(script_id, {}, timeout_s=60, scripts_root=SCRIPTS, **shell)
    assert r.fault == "not_found", r
    assert r.value is None


def _poll(predicate, bound_s: float = 5.0) -> bool:
    deadline = time.monotonic() + bound_s
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def test_timeout_kills_the_tree(shell, tmp_path):
    pid_file = tmp_path / "pid"
    r = run("tree_sleep", {"pid_file": str(pid_file)}, timeout_s=3, scripts_root=SCRIPTS, **shell)
    assert r.fault == "timeout" and r.value is None
    assert _poll(lambda: pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip().isdigit())
    pid = int(pid_file.read_text(encoding="utf-8"))
    assert _poll(lambda: not _alive(pid))


def test_non_terminating_error_is_a_fault(shell):
    """A function that ignores the caller's ErrorActionPreference writes a non-terminating error and returns a
    value: that must be a fault, never a success (fails closed through $Error)."""
    r = run("non_terminating", {}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert r.fault == "script_error" and r.value is None, r
    assert r.error is not None and r.error["id"].startswith("GavelNonTerminating"), r


def test_params_decode_failure_is_a_gavel_error(shell):
    """Keys differing only in case cannot be decoded by ConvertFrom-Json: the failure is a gavel_error line."""
    r = run("echo", {"a": 1, "A": 2}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert r.fault == "script_error" and r.value is None, r
    assert r.error is not None and r.error["type"] and r.error["id"], r


def test_single_object_and_empty_are_arrays(shell):
    one = run("single_object", {}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert one.fault is None and one.value == [{"a": 1}], one
    none = run("nothing", {}, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert none.fault is None and none.value == [], none


def test_date_like_strings_round_trip(shell):
    """PowerShell 7's ConvertFrom-Json would turn these into DateTime; the runner decodes with -DateKind String
    (Task 2 fix round 1), and 5.1 never coerced them."""
    params = {"iso": "2026-12-12T01:02:03.1234567Z", "ms": "/Date(0)/", "plain": "2026-12-12T01:02:03"}
    r = run("echo", params, timeout_s=30, scripts_root=SCRIPTS, **shell)
    assert r.fault is None, r
    assert r.value == [params]

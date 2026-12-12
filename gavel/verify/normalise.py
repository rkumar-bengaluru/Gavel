"""Status, StartType and scheduled-task State names (global constraints, enum forms; M4a C14).

WAM under PowerShell 5.1 reports the enums as integers, WinSim and PowerShell 7 as strings; Gavel accepts
either everywhere it parses them and works only with the names. Anything else is a ValueError, so a probe
that reports an unknown value fails closed.
"""

from __future__ import annotations

STATUS_NAMES: tuple[str, ...] = (
    "Stopped", "StartPending", "StopPending", "Running", "ContinuePending", "PausePending", "Paused",
)  # PS 5.1: 1..7
START_TYPE_NAMES: tuple[str, ...] = ("Boot", "System", "Automatic", "Manual", "Disabled")  # PS 5.1: 0..4
TASK_STATE_NAMES: tuple[str, ...] = ("Unknown", "Disabled", "Queued", "Ready", "Running")  # StateEnum 0..4


def _name(v: object, names: tuple[str, ...], first: int, what: str) -> str:
    if isinstance(v, str) and v in names:
        return v
    if isinstance(v, int) and not isinstance(v, bool) and first <= v < first + len(names):
        return names[v - first]
    raise ValueError(f"not a {what}: {v!r}")


def status_name(v: int | str) -> str:
    """1..7 or a Status name -> the Status name."""
    return _name(v, STATUS_NAMES, 1, "service Status")


def start_type_name(v: int | str) -> str:
    """0..4 or a StartType name -> the StartType name."""
    return _name(v, START_TYPE_NAMES, 0, "service StartType")


def task_state_name(v: int | str) -> str:
    """0..4 or a scheduled-task State name -> the State name."""
    return _name(v, TASK_STATE_NAMES, 0, "scheduled task State")

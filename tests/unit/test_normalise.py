"""Status and StartType normalisation (global constraints: PS 5.1 integers or strings everywhere Gavel parses)."""

from __future__ import annotations

import pytest

from gavel.verify.normalise import start_type_name, status_name

STATUSES = ["Stopped", "StartPending", "StopPending", "Running", "ContinuePending", "PausePending", "Paused"]
START_TYPES = ["Boot", "System", "Automatic", "Manual", "Disabled"]


def test_status_name_accepts_int_and_string():
    assert status_name(4) == "Running" and status_name("Running") == "Running"
    for bad in (9, "Bogus"):
        with pytest.raises(ValueError):
            status_name(bad)


def test_status_name_full_table():
    assert [status_name(i) for i in range(1, 8)] == STATUSES
    assert [status_name(s) for s in STATUSES] == STATUSES


@pytest.mark.parametrize("bad", [0, 8, -1, True, False, 4.0, None, "running", " Running", "4", [], {}])
def test_status_name_rejects(bad):
    with pytest.raises(ValueError):
        status_name(bad)


def test_start_type_name_full_table():
    assert [start_type_name(i) for i in range(5)] == START_TYPES
    assert [start_type_name(s) for s in START_TYPES] == START_TYPES


@pytest.mark.parametrize("bad", [5, -1, True, 2.0, None, "automatic", "Auto", "2"])
def test_start_type_name_rejects(bad):
    with pytest.raises(ValueError):
        start_type_name(bad)

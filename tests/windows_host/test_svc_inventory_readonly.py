"""The svc_inventory probe on this machine, under PowerShell 5.1 and 7 (M6 Task 14, D13). Read-only and non-elevated:
the script only enumerates services (Get-Service). The test checks the shape only and writes nothing: no service
name of this machine is asserted on, printed into a file or committed (D18)."""

from __future__ import annotations

import pytest

from gavel.verify.normalise import STATUS_NAMES
from gavel.windows.probes import WindowsProbeError, run_probe

pytestmark = pytest.mark.windows_host


def test_svc_inventory_shape(shell):
    rows = run_probe("svc_inventory", {}, timeout_s=120, **shell)
    assert isinstance(rows, list) and len(rows) > 0
    for r in rows:
        assert list(r) == ["name", "display_name", "status"]
        assert isinstance(r["name"], str) and r["name"] and isinstance(r["display_name"], str)
        assert r["status"] in STATUS_NAMES
    folded = [r["name"].casefold() for r in rows]
    assert len(set(folded)) == len(folded)  # service names are unique, case-insensitively
    assert "eventlog" in folded  # a service every Windows machine has


def test_svc_inventory_takes_no_arguments(shell):
    with pytest.raises(WindowsProbeError) as e:
        run_probe("svc_inventory", {"name": "EventLog"}, **shell)
    assert e.value.fault == "bad_arg"  # refused before PowerShell starts

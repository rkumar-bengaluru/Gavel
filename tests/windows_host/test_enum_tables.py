"""M4b-1 Task 6: the PriorityClass display table against .NET, on both shells (read-only, as M4a C14 did)."""

from __future__ import annotations

from pathlib import Path

import pytest

from gavel.tools.display import ENUM_TABLES
from gavel.windows.ps import run

pytestmark = pytest.mark.windows_host

SCRIPTS = Path(__file__).parent / "scripts"


def test_process_priority_table_matches_dotnet(shell):
    r = run("process_priority", {}, timeout_s=60, scripts_root=SCRIPTS, **shell)
    assert r.fault is None, r
    (tables,) = r.value if isinstance(r.value, list) else [r.value]
    got = {int(n): name for n, name in tables["priority"].items()}
    assert got == dict(ENUM_TABLES["process_priority"])

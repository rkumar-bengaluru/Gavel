"""Fixtures for tests on the real machine (M4a C17): real PowerShell and real WAM, read-only, opt-in with
`-m windows_host`. Every test here refuses to run elevated (C3)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from gavel.windows.host import is_elevated


@pytest.fixture(autouse=True)
def _non_elevated():
    if is_elevated():
        pytest.fail("windows_host tests must run non-elevated")


@pytest.fixture(params=["powershell", "pwsh"])
def shell(request, record_property):
    """The runner's shell keyword arguments; `pwsh` is resolved once with shutil.which (C6) and recorded."""
    if request.param == "powershell":
        return {"shell": "powershell", "pwsh_path": None}
    path = shutil.which("pwsh")
    if path is None:
        pytest.skip("pwsh not found on PATH")
    record_property("pwsh_path", path)
    return {"shell": "pwsh", "pwsh_path": path}


@pytest.fixture
def wam_root() -> Path:
    value = os.environ.get("GAVEL_WAM_ROOT")
    if not value:
        pytest.skip("GAVEL_WAM_ROOT is not set")
    return Path(value)

"""The M4a live model run starts only on a positive opt-in: `-m windows_host` alone must not run it (final review).

Each check runs pytest with --setup-only, which sets fixtures up but never runs a test body, so no model or WAM is
started here whatever the gate does.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.live.optin import live_opted_in

ROOT = Path(__file__).resolve().parents[2]
LIVE = "tests/live/test_m4a_readonly_live.py"
REASON = "live model run: select it with -m live or -m 'live and windows_host'"


def _setup_only(markexpr: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", LIVE, "-m", markexpr, "--setup-only", "-rs", "-p", "no:cacheprovider",
         "-o", "addopts="],
        check=False, cwd=ROOT, capture_output=True, encoding="utf-8", timeout=120)
    return proc.stdout


def test_windows_host_alone_skips_the_live_run():
    out = _setup_only("windows_host")
    assert "1 skipped" in out, out
    assert REASON in out, out


@pytest.mark.parametrize("markexpr", ["live", "live and windows_host"])
def test_naming_live_opts_in(markexpr):
    out = _setup_only(markexpr)
    assert REASON not in out, out
    assert "skipped" not in out, out


def test_windows_host_and_not_live_deselects_it():
    out = _setup_only("windows_host and not live")
    assert "1 deselected" in out, out


@pytest.mark.parametrize("expr,want", [("live", True), ("live and windows_host", True), ("windows_host", False),
    ("windows_host and not live", False), ("not live", False), ("live or windows_host", False), ("", False),
    ("delivery", False)])
def test_live_opted_in_evaluates_the_expression(expr, want):
    assert live_opted_in(expr) is want

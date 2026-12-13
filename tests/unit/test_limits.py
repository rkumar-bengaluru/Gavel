"""gavel/mcp/limits.py holds the SDK-free helpers moved out of dispatch.py; dispatch re-exports them."""

from __future__ import annotations

from pathlib import Path

import pytest

from gavel.mcp import dispatch, limits

MOVED = ["call_deadline_s", "ServerError", "_protocol_error", "_leaf", "_errlog", "_harness_read_allowed", "_watched"]


@pytest.mark.parametrize("name", MOVED)
def test_dispatch_reexports_moved_helpers(name):
    assert getattr(dispatch, name) is getattr(limits, name)


def test_dispatch_py_fits_the_line_budget():
    lines = Path(dispatch.__file__).read_text(encoding="utf-8").count("\n")
    assert lines <= 600  # the plan's bound after M4a Task 6b (550 was Task 6a's own target, not a cap)

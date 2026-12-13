"""Test-only fakes (M4b-1 D14, D15).

`unproven_registry` is the one place that builds a ToolRegistry with `allow_unproven=True`, so a test can reach a
tool that is hidden until VM proof (gavel/tools/proof.py). A static test holds this
(tests/nobypass/test_static.py::test_allow_unproven_only_in_the_helper): the keyword appears nowhere else.
"""

from __future__ import annotations

from typing import Any

from gavel.tools.registry import ToolRegistry


def unproven_registry(*args: Any, **kw: Any) -> ToolRegistry:
    """A ToolRegistry (same arguments) that does not hide the AWAITING_VM_PROOF tools. Their declared fields still
    count (D26): a tool stays hidden until bind_enforcers names every enforcer it needs."""
    return ToolRegistry(*args, **kw, allow_unproven=True)

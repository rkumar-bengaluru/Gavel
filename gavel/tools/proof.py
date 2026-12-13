"""Tools hidden until proven on a real machine (M4b-1 D14).

A tool listed here is dropped from the model's view and refused by the floor as tool_not_available, whatever its
manifest says, unless the registry was built with allow_unproven=True. That keyword has no CLI flag and no
environment variable: only the test helper tests/fakes/__init__.py::unproven_registry passes it (a static test
holds this). A key is removed only in the commit that records, for that tool, the M4b-2 VM scenario passing on
real objects and the contract suite's `vm` parameter passing.
"""

from __future__ import annotations

AWAITING_VM_PROOF = frozenset({("windows-admin-mcp", "scheduler_delete"), ("windows-admin-mcp", "processes_kill")})

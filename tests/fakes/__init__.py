"""Test-only fakes (M4b-1 D14, D15, D25).

`unproven_registry` is the one place that builds a ToolRegistry with `allow_unproven=True`, so a test can reach a
tool that is hidden until VM proof (gavel/tools/proof.py). A static test holds this
(tests/nobypass/test_static.py::test_allow_unproven_only_in_the_helper): the keyword appears nowhere else.

`HOST_INFO_DEF` and `host_info_text` are the one shared way an in-process fake with a mutating tool serves the
target's elevation (P16): Gavel refuses every mutation unless a startup `sim_probe_host_info` read says
`elevated: true` (D25, fail closed), so such a fake lists HOST_INFO_DEF and answers it with host_info_text().

`SVC_INVENTORY_DEF` and `svc_inventory_text` are, likewise, the one shared way an in-process fake that serves a
`services_*` or `diagnose_service` tool serves the live service inventory (M6 D13, P21): every batch with such a call
makes one `sim_probe_svc_inventory` harness read, and without its rows ArgValidate fails closed. Such a fake lists
SVC_INVENTORY_DEF and answers it with svc_inventory_text(rows), the rows from its own state.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from gavel.models.profiles import ARMS
from gavel.tools.registry import ToolDefinition, ToolRegistry

# The M6a test profile (Owner answer C): `test-frontier` loaded with these overrides. The shipped qwen3 profiles stay
# frontier, so no test file or recording is touched; replay rebuilds it from the recorded `profile_overrides`.
SMALL_TEST: dict[str, Any] = {"size_class": "small", "thinking": "off"}


def arm_overrides(arm: str) -> dict:
    """The overrides of a 2x2 arm's test profile (P5): SMALL_TEST | ARMS[arm], plus exposure_k 12 for a category arm
    (category_then_tools refuses to load without it) and, for the NLT arms, arg_mode prompt_json_validated (a mode
    the step driver supports) and the run seed 7 that candidate_order seeded_shuffle needs."""
    if arm not in ARMS:
        raise ValueError(f"no test profile for arm {arm!r}")
    return (SMALL_TEST | ARMS[arm] | ({"exposure_k": 12} if arm in ("B", "D") else {})
            | ({"arg_mode": "prompt_json_validated", "seed": 7} if arm in ("C", "D") else {}))


HOST_INFO = "sim_probe_host_info"
HOST_INFO_DEF = ToolDefinition("windows-admin-mcp", HOST_INFO, "Test fake: host facts read at startup (elevated).",
                               {"type": "object", "properties": {}, "required": []}, None)


def host_info_text(elevated: Any = True) -> str:
    """What a fake answers to sim_probe_host_info: {"elevated": <value>} (a non-bool tests fail-closed)."""
    return json.dumps({"elevated": elevated})


SVC_INVENTORY = "sim_probe_svc_inventory"
SVC_INVENTORY_DEF = ToolDefinition("windows-admin-mcp", SVC_INVENTORY,
                                   "Test fake: every service's name, display name and status.",
                                   {"type": "object", "properties": {}, "required": []}, None)


def svc_inventory_text(rows: Iterable[Mapping[str, Any]]) -> str:
    """What a fake answers to sim_probe_svc_inventory: [{name, display_name, status}], one per row of its state."""
    return json.dumps([{"name": r["name"], "display_name": r.get("display_name", r["name"]),
                        "status": r.get("status", "Running")} for r in rows])


def unproven_registry(*args: Any, **kw: Any) -> ToolRegistry:
    """A ToolRegistry (same arguments) that does not hide the AWAITING_VM_PROOF tools. Their declared fields still
    count (D26): a tool stays hidden until bind_enforcers names every enforcer it needs."""
    return ToolRegistry(*args, **kw, allow_unproven=True)

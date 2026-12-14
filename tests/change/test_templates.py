"""derive_inverse and the M4a Task 9 inverse steps; a harness_action inverse is derived from M4b-1 Task 9 (D12)."""

from __future__ import annotations

import pytest

from gavel.change.templates import derive_inverse
from gavel.change.types import InverseAction, TemplateError
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import InverseStep, load_manifests

SCOPE = {"service:Spooler": {"name": "Spooler", "dependents": []}}


def test_harness_action_inverse_needs_task_args_and_is_never_mixed():
    """D12: a harness-action step fills {taskPath}/{taskName} only, and never mixes with tool steps (fail closed)."""
    step = InverseStep(harness_action="task_restore_xml", args={"path": "{name}"}, caveat="c")
    with pytest.raises(TemplateError, match="no taskPath"):
        derive_inverse([step], {"name": "Spooler"}, SCOPE)
    tool_step = InverseStep(tool="services_start", args={"name": "{name}"})
    with pytest.raises(TemplateError, match="mixes harness actions and tool steps"):  # one such step refuses them all
        derive_inverse([tool_step, step], {"name": "Spooler"}, SCOPE)
    assert derive_inverse([tool_step], {"name": "Spooler"}, SCOPE) == (InverseAction("services_start", {"name": "Spooler"}),)
    with pytest.raises(TemplateError, match="outside the grammar"):  # {name} is not a harness-action field
        derive_inverse([step], {"name": "T", "taskName": "T", "taskPath": "\\"}, SCOPE)


def test_shipped_scheduler_delete_inverse_is_not_derived_without_the_snapshot_xml():
    m = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", "scheduler_delete")]
    with pytest.raises(TemplateError, match="no exported task XML"):
        derive_inverse(m.inverse, {"name": "T", "taskName": "T", "taskPath": "\\"}, {})

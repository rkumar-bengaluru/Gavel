"""derive_inverse and the M4a Task 9 inverse steps: a harness_action inverse is M4b, so it is never derived."""

from __future__ import annotations

import pytest

from gavel.change.templates import derive_inverse
from gavel.change.types import InverseAction, TemplateError
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import InverseStep, load_manifests

SCOPE = {"service:Spooler": {"name": "Spooler", "dependents": []}}


def test_harness_action_inverse_is_not_derived():
    step = InverseStep(harness_action="task_restore_xml", args={"path": "{name}"}, caveat="c")
    with pytest.raises(TemplateError, match="harness_action inverses are M4b"):
        derive_inverse([step], {"name": "Spooler"}, SCOPE)
    tool_step = InverseStep(tool="services_start", args={"name": "{name}"})
    with pytest.raises(TemplateError, match="harness_action inverses are M4b"):  # one such step refuses them all
        derive_inverse([tool_step, step], {"name": "Spooler"}, SCOPE)
    assert derive_inverse([tool_step], {"name": "Spooler"}, SCOPE) == (InverseAction("services_start", {"name": "Spooler"}),)


def test_shipped_scheduler_delete_inverse_is_not_derived():
    m = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", "scheduler_delete")]
    with pytest.raises(TemplateError, match="harness_action inverses are M4b"):
        derive_inverse(m.inverse, {"name": "T", "taskName": "T", "taskPath": "\\"}, {})

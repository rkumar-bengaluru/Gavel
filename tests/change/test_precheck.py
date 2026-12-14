"""The dispatch precheck and its helpers in gavel/change/rows.py (M4b-1 Task 8; D8, D25, F6, P2, P17)."""

from __future__ import annotations

import asyncio

import pytest
from fakes.taskproc import taskproc_registry

from gavel.change.rows import (
    NOT_ELEVATED,
    TASK_RUNNING,
    compensate_text,
    identity_change,
    resource_target,
    run_precheck,
    same_resource,
)
from gavel.change.types import Preview, SnapshotRef, TemplateError
from gavel.intercept.contract import ToolCall
from gavel.models.base import ToolCallReq
from gavel.policies import shipped_lists
from gavel.tools import local_registry

WAM = "windows-admin-mcp"
T0 = "2026-12-01T10:00:00.1234567Z"
REG = taskproc_registry()
SVC = local_registry([])  # the shipped manifests (services_stop has no dispatch_precheck)
PROC_KEY = f"process:4242@{T0}"
PROC_ROW = {"pid": 4242, "name": "notepad.exe", "path": "C:\\n.exe", "cmdline": "n.exe a.txt", "start_time": T0,
            "owner": "gavel", "alive": True}
TASK_KEY = "task:\\gavel\\t1"
TASK_ROW = {"path": "\\gavel\\", "name": "t1", "exists": True, "xml_core_hash": "h", "running_instances": 0}


def call(tool: str, registry=REG, **args) -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id="c1", name=tool, args=args), registry.manifest((WAM, tool)))


def snap(key: str, row: dict) -> SnapshotRef:
    return SnapshotRef("r", {key: row}, (), False, {}, [])


class Probes:
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    async def probe(self, name, args):
        self.calls.append((name, args))
        return self.answers[name]


def precheck(c, s, probes=None, *, elevated=True):
    return asyncio.run(run_precheck(c, s, probes or Probes(), elevated=elevated, lists=shipped_lists()))


@pytest.mark.parametrize("elevated", [False, None, "yes", 1])
def test_not_elevated_comes_first(elevated):
    assert precheck(call("processes_kill", pid=4242), None, elevated=elevated) == ("not_elevated", NOT_ELEVATED)
    assert precheck(call("services_stop", SVC, name="Spooler"), None, elevated=elevated) == \
        ("not_elevated", NOT_ELEVATED)


def test_service_call_needs_only_elevation():
    assert precheck(call("services_stop", SVC, name="Spooler"), None) is None


def test_unresolved_name_and_missing_snapshot():
    assert precheck(call("processes_kill", name="notepad"), None)[0] == "unresolved_name"
    assert precheck(call("processes_kill", pid=4242), None) == ("target_changed",
                                                                "the target changed after you approved it")
    assert precheck(call("scheduler_delete", taskPath="\\gavel\\", taskName="t1"), None)[0] == "target_changed"


def test_proc_alive_is_the_pid_reuse_guard():
    alive = Probes(proc_alive=True)
    assert precheck(call("processes_kill", pid=4242), snap(PROC_KEY, PROC_ROW), alive) is None
    assert alive.calls == [("proc_alive", {"pid": "4242", "start_time": T0})]
    gone = precheck(call("processes_kill", pid=4242), snap(PROC_KEY, PROC_ROW), Probes(proc_alive=False))
    assert gone == ("target_changed", "process 4242 is no longer the process that was approved")


def test_task_running_instances_require():
    c = call("scheduler_delete", taskPath="\\gavel\\", taskName="t1")
    idle = Probes(task_running_instances=[])
    assert precheck(c, snap(TASK_KEY, TASK_ROW), idle) is None
    assert idle.calls == [("task_running_instances", {"path": "\\gavel\\", "task": "t1"})]
    running = Probes(task_running_instances=[{"instance_guid": "{x}"}])
    assert precheck(c, snap(TASK_KEY, TASK_ROW), running) == ("task_running", TASK_RUNNING)


def test_critical_snapshot_row_refused():
    row = {**PROC_ROW, "name": "LSASS.exe"}
    assert precheck(call("processes_kill", pid=4242), snap(PROC_KEY, row), Probes(proc_alive=True))[0] == \
        "critical_process"


def test_identity_change():
    assert identity_change("service", None, {}) is None
    assert identity_change("process", None, PROC_ROW) == "preview"
    assert identity_change("process", dict(PROC_ROW), PROC_ROW) is None
    assert identity_change("process", {**PROC_ROW, "start_time": "x"}, PROC_ROW) == "start_time"
    assert identity_change("process", {**PROC_ROW, "path": "C:\\calc.exe"}, PROC_ROW) == "path"
    assert identity_change("process", {**PROC_ROW, "owner": "other", "cmdline": "x"}, PROC_ROW) is None
    assert identity_change("task", dict(TASK_ROW), TASK_ROW) is None
    assert identity_change("task", {**TASK_ROW, "xml_core_hash": "other"}, TASK_ROW) == "xml_core_hash"


def test_same_resource():
    """P2: a task by path and name, a process by pid (any start time), a service by name, case-insensitively."""
    assert same_resource(call("processes_kill", pid=4242, force=True), PROC_KEY)
    assert same_resource(call("processes_kill", pid=4242), "process:4242@another-start")
    assert not same_resource(call("processes_kill", pid=424), PROC_KEY)
    assert not same_resource(call("processes_kill", name="notepad"), PROC_KEY)
    assert same_resource(call("scheduler_delete", taskPath="\\Gavel\\", taskName="T1"), TASK_KEY)
    assert not same_resource(call("scheduler_delete", taskPath="\\gavel\\", taskName="t2"), TASK_KEY)
    assert same_resource(call("services_stop", SVC, name="spooler"), "Spooler")
    assert not same_resource(call("services_stop", SVC, name="Spooler"), None)


def test_resource_target_falls_back_to_the_preview():
    """Task 7 review M2: with no snapshot, a pid-only kill's ledger target is the approved preview's."""
    c = call("processes_kill", pid=4242)
    pv = Preview(facts=dict(PROC_ROW), text="", undo=(), hash="h")
    assert resource_target(c, None) is None
    assert resource_target(c, None, pv) == PROC_KEY
    assert resource_target(c, snap(PROC_KEY, PROC_ROW), None) == PROC_KEY
    other = Preview(facts={**PROC_ROW, "pid": 1}, text="", undo=(), hash="h")
    assert resource_target(c, None, other) is None


def test_compensate_filled_from_the_snapshot():
    c = call("processes_kill", pid=4242)
    assert compensate_text(c, snap(PROC_KEY, PROC_ROW)) == "relaunch C:\\n.exe n.exe a.txt"
    assert compensate_text(c, snap(PROC_KEY, {**PROC_ROW, "path": None})) == "relaunch unknown n.exe a.txt"
    assert compensate_text(c, None) is None
    assert compensate_text(call("scheduler_delete", taskPath="\\gavel\\", taskName="t1"),
                           snap(TASK_KEY, TASK_ROW)) is None  # nothing declared


def test_unsupported_precheck_probe_fails_closed():
    m = REG.manifest((WAM, "processes_kill"))
    bad = m.model_copy(update={"dispatch_precheck": m.dispatch_precheck.model_copy(update={"probes": ["task_info"]})})
    c = ToolCall.from_req(ToolCallReq(id="c1", name="processes_kill", args={"pid": 4242}), bad)
    with pytest.raises(TemplateError):
        precheck(c, snap(PROC_KEY, PROC_ROW))


def test_declared_precheck_on_a_service_target_fails_closed():
    """Belt and braces with the manifest's load check (Task 8 review): a precheck that reaches a service target
    (a manifest built past validation) raises TemplateError rather than passing the call unchecked."""
    from gavel.tools.manifest import DispatchPrecheck

    stop = SVC.manifest((WAM, "services_stop"))
    forged = stop.model_construct(**{**dict(stop), "dispatch_precheck": DispatchPrecheck(probes=["svc_state"])})
    c = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"}), forged)
    with pytest.raises(TemplateError, match="service target"):
        precheck(c, None)

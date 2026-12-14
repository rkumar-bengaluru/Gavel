"""task_restore_xml as a harness action (M4b-1 D12, D13, D14, D26; F9, F30): reversible snapshot_restore, the restore
on the test fake (impl test, served in process: nothing touches this machine), and the hidden-tool gates."""

from __future__ import annotations

import pytest
from fakes import unproven_registry
from fakes.taskproc import FakeTask, task_xml, taskproc_registry, taskproc_rig

from gavel.change import actions
from gavel.change.actions import COMMAND_HEADROOM, harness_action_key
from gavel.change.response import REVERSIBLE, plan_response
from gavel.change.templates import derive_inverse
from gavel.change.types import InverseAction, TemplateError
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import DispatchRefused, ToolCall
from gavel.models.base import ToolCallReq
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ENFORCERS, EXECUTOR, InverseStep, load_manifests
from gavel.tools.pins import load_pins
from gavel.tools.proof import AWAITING_VM_PROOF
from gavel.tools.registry import ToolRegistry
from gavel.tools.servers import ServerSpec
from gavel.windows.ps import ACTION_SCRIPTS_ROOT, MAX_COMMAND_LINE, encoded_length

WAM = "windows-admin-mcp"
FOLDER = "\\gavel\\"
SCHED = (WAM, "scheduler_delete")
KILL = (WAM, "processes_kill")
SHIPPED = load_manifests(MANIFEST_ROOT)


def _spec(name: str, impl: str) -> ServerSpec:
    return ServerSpec(name=name, impl=impl, executable="", argv=(), package="p", commit=None, launch=())


def _events(rig, kind: str) -> list[dict]:
    return [e.payload for e in rig.log.events if e.kind == kind]


def _big_xml(kb: int) -> str:
    """A task XML of about `kb` KB: one Exec action whose Arguments pad it out."""
    return task_xml(arguments="/q " + "a" * (kb * 1024))


# --- where a harness action goes (F30) --------------------------------------------------------------------------


def test_no_sim_action_fallback_on_real_wam():
    """F30: real WAM (impl wam) with no gavel-actions has no key; WinSim or the fake gets sim_action_*; gavel-actions
    (impl actions or test) gets action_*, whatever WAM is; an action Gavel does not know has none."""
    a = "task_restore_xml"
    assert harness_action_key(a, [_spec(WAM, "wam")]) is None
    assert harness_action_key(a, [_spec(WAM, "wam"), _spec("gavel-probes", "probes")]) is None
    assert harness_action_key(a, []) is None
    assert harness_action_key(a, [_spec(WAM, "winsim")]) == (WAM, "sim_action_task_restore_xml")
    assert harness_action_key(a, [_spec(WAM, "test")]) == (WAM, "sim_action_task_restore_xml")
    for impl in ("actions", "test"):
        for wam in ("wam", "winsim"):
            assert harness_action_key(a, [_spec(WAM, wam), _spec("gavel-actions", impl)]) == (
                "gavel-actions", "action_task_restore_xml")
    assert harness_action_key(a, [_spec(WAM, "wam"), _spec("gavel-actions", "probes")]) is None
    assert harness_action_key("format_disk", [_spec(WAM, "test")]) is None


# --- derive_inverse and the command-line limit (F9) -------------------------------------------------------------


def _restore_inverse(xml: str) -> tuple[InverseAction, ...]:
    m = SHIPPED[SCHED]
    scope = {f"task:{FOLDER}t1": {"path": FOLDER, "name": "t1", "xml": xml}}
    return derive_inverse(m.inverse, {"taskPath": FOLDER, "taskName": "t1", "name": "t1"}, scope)


def test_derive_inverse_builds_the_harness_action():
    xml = task_xml()
    (a,) = _restore_inverse(xml)
    assert a == InverseAction("task_restore_xml", {"xml": xml, "path": FOLDER, "name": "t1"},
                              harness_action="task_restore_xml")
    assert a.to_json() == {"tool": "task_restore_xml", "args": {"xml": xml, "path": FOLDER, "name": "t1"},
                           "harness_action": "task_restore_xml"}
    assert InverseAction("services_start", {"name": "x"}).to_json() == {"tool": "services_start",
                                                                         "args": {"name": "x"}}  # unchanged
    with pytest.raises(TemplateError, match="no exported task XML"):
        derive_inverse(SHIPPED[SCHED].inverse, {"taskPath": FOLDER, "taskName": "t1", "name": "t1"}, {})
    unknown = InverseStep(harness_action="format_disk", args={"path": "{taskPath}"}, caveat="c")
    with pytest.raises(TemplateError, match="outside the grammar"):
        derive_inverse([unknown], {"taskPath": FOLDER, "taskName": "t1", "name": "t1"}, {})
    mixed = [InverseStep(tool="services_start", args={"name": "{name}"}), *SHIPPED[SCHED].inverse]
    with pytest.raises(TemplateError, match="mixes"):
        derive_inverse(mixed, {"taskPath": FOLDER, "taskName": "t1", "name": "t1"}, {})


def test_20kb_task_xml_is_not_reversible():
    """F9: a 20 KB task XML makes the restore command line too long (the runner's own encoding, measured without
    running anything): not reversible; a 2 KB XML stays reversible."""
    m, servers = SHIPPED[SCHED], [_spec(WAM, "test")]
    (big,) = _restore_inverse(_big_xml(20))
    (small,) = _restore_inverse(_big_xml(2))
    assert encoded_length("task_restore_xml", big.args, scripts_root=ACTION_SCRIPTS_ROOT) > MAX_COMMAND_LINE
    assert encoded_length("task_restore_xml", small.args, scripts_root=ACTION_SCRIPTS_ROOT) + COMMAND_HEADROOM \
        < MAX_COMMAND_LINE
    assert actions.reversible(m, (big,), servers) is False
    assert actions.reversible(m, (small,), servers) is True
    assert actions.reversible(m, (small,), [_spec(WAM, "wam")]) is False  # no key on real WAM (F30)
    assert actions.reversible(m, (), servers) is False


async def test_20kb_task_xml_refuses_scheduler_delete(tmp_path):
    """D13: the snapshot of a task whose restore cannot fit is not reversible, so the call is refused: logged
    reversible false, then a snapshot@1 not_reversible refusal; nothing is opened or sent."""
    rig = await taskproc_rig(tmp_path, [FakeTask(FOLDER, "t1", _big_xml(20))], [])
    try:
        [result] = await rig.batch(("scheduler_delete", {"taskPath": FOLDER, "taskName": "t1"}))
    finally:
        await rig.pipeline.aclose()
    (snap,) = _events(rig, kinds.SNAPSHOT_TAKEN)
    assert snap["reversible"] is False
    refusals = [d for d in _events(rig, kinds.DECISION_MADE) if d["interceptor"] == "snapshot@1"]
    assert [d["reason"] for d in refusals] == ["not_reversible"]
    assert result.text == actions.NOT_REVERSIBLE
    assert not _events(rig, kinds.LEDGER_OPENED) and rig.sent("scheduler_delete") == []
    assert [t.name for t in rig.tasks] == ["t1"]


async def test_2kb_task_snapshot_is_reversible(tmp_path):
    rig = await taskproc_rig(tmp_path, [FakeTask(FOLDER, "t1", _big_xml(2))], [])
    try:
        c = ToolCall.from_req(ToolCallReq(id="c1", name="scheduler_delete", args={"taskPath": FOLDER,
                                                                                  "taskName": "t1"}),
                              rig.pipeline.registry.manifest(SCHED))
        pv = await rig.executor.preview(c, step_id="s")
        snap = await rig.executor.snapshot(c, pv, step_id="s")
    finally:
        await rig.pipeline.aclose()
    assert snap.reversible is True and [a.harness_action for a in snap.inverse] == ["task_restore_xml"]


async def test_snapshot_on_real_wam_is_refused(tmp_path):
    """F30 at the executor: an executor configured with real WAM only (no gavel-actions) refuses scheduler_delete at
    the snapshot, as not reversible (here the fake's spec is relabelled impl wam for the executor only)."""
    rig = await taskproc_rig(tmp_path, [FakeTask(FOLDER, "t1", task_xml())], [])
    rig.executor._servers = (_spec(WAM, "wam"),)
    try:
        c = ToolCall.from_req(ToolCallReq(id="c1", name="scheduler_delete", args={"taskPath": FOLDER,
                                                                                  "taskName": "t1"}),
                              rig.pipeline.registry.manifest(SCHED))
        pv = await rig.executor.preview(c, step_id="s")
        with pytest.raises(DispatchRefused, match="not_reversible"):
            await rig.executor.snapshot(c, pv, step_id="s")
    finally:
        await rig.pipeline.aclose()


# --- the restore itself ------------------------------------------------------------------------------------------


async def test_task_restore_after_running_instance_mismatch(tmp_path):
    """The fake's delete succeeds but an instance keeps running: mismatch (exact), so the rollback sends
    sim_action_task_restore_xml with the snapshot XML, verifies the restore (exists, xml_core_hash), escalates on the
    post-execution card, and the ledger entry closes rolled_back."""
    xml = task_xml()
    rig = await taskproc_rig(tmp_path, [FakeTask(FOLDER, "t1", xml)], [])

    def orphan(fake) -> None:  # just before the confirmed delete runs: its running instance outlives the task
        fake.instances[(FOLDER, "t1")] = 1

    rig.fake.on_read("confirm_action", 1, orphan)
    try:
        [result] = await rig.batch(("scheduler_delete", {"taskPath": FOLDER, "taskName": "t1"}))
    finally:
        await rig.pipeline.aclose()
    assert (result.verification, result.response) == ("mismatch", "rollback_escalate"), result.text
    assert rig.sent("sim_action_task_restore_xml") == [{"xml": xml, "path": FOLDER, "name": "t1"}]
    assert [(t.path, t.name, t.xml) for t in rig.tasks] == [(FOLDER, "t1", xml)]
    (started,) = _events(rig, kinds.ROLLBACK_STARTED)
    assert [a["harness_action"] for a in started["actions"]] == ["task_restore_xml"]
    (done,) = _events(rig, kinds.ROLLBACK_COMPLETED)
    assert done["verified"] is True and done["diff"] == []
    restore = [v for v in _events(rig, kinds.VERIFICATION_COMPLETED) if v.get("rollback")]
    assert [v["outcome"] for v in restore] == ["verified"]
    dispatched = [e for e in _events(rig, kinds.TOOL_DISPATCHED) if e.get("purpose") == "rollback"]
    assert [(d["server"], d["tool"]) for d in dispatched] == [(WAM, "sim_action_task_restore_xml")]
    states = {e["tool"]: e["state"] for e in rig.executor.ledger.report()["unverified"]}
    assert states["scheduler_delete"] == "rolled_back"
    post = [c for c in rig.approvals.cards if c.kind == "post_execution"]
    assert len(post) == 1


async def test_task_still_there_has_no_restore_action(tmp_path):
    """D13: a silently dropped delete leaves the task in place: the rollback has no action and escalates."""
    rig = await taskproc_rig(tmp_path, [FakeTask(FOLDER, "t1", task_xml())], [], noop=True)
    try:
        [result] = await rig.batch(("scheduler_delete", {"taskPath": FOLDER, "taskName": "t1"}))
    finally:
        await rig.pipeline.aclose()
    assert result.verification == "mismatch" and result.response == "rollback_escalate", result.text
    (started,) = _events(rig, kinds.ROLLBACK_STARTED)
    assert started["actions"] == [] and rig.sent("sim_action_task_restore_xml") == []


# --- the response table and the hidden-tool gates (D13, D14, D26) ----------------------------------------------


def test_snapshot_restore_reversible_table():
    assert "snapshot_restore" in REVERSIBLE
    assert plan_response("destructive", "snapshot_restore", "mismatch", "exact") == "rollback_escalate"
    assert plan_response("destructive", "snapshot_restore", "unknown", "exact") == "ledger_escalate"
    assert SHIPPED[SCHED].on_outcome.mismatch == "rollback_then_escalate"


def test_unenforced_is_empty_with_full_chain():
    """D26: with the required bundle enforcing, neither worked-example tool declares an unenforced field, and no
    field maps to the old staging id."""
    registry = taskproc_registry()
    from gavel.change.executor import InProcessChangeExecutor

    items = required_interceptors(registry, Budgets(tokens=1), BudgetState(), InProcessChangeExecutor(registry))
    registry.bind_enforcers(i.id for i in items)
    for key in (SCHED, KILL):
        assert registry.manifest(key).unenforced(registry.enforced) == [], key
        assert registry.available(key), key
    assert "unimplemented" not in set(ENFORCERS.values())
    assert ENFORCERS["inverse.harness_action"] == ENFORCERS["compensate"] == ("rollback", "settle_verify", "snapshot")
    assert ENFORCERS["dispatch_precheck"] == EXECUTOR  # the one field the always-bound executor applies itself
    from gavel.tools import manifest

    assert not hasattr(manifest, "UNIMPLEMENTED") and not hasattr(manifest.ToolManifest, "unimplemented")


def _registry_with(server_impl: str, defs_impl: str = "wam", **kw) -> ToolRegistry:
    from gavel.tools.pins import load_pinned_definitions

    pins = load_pins(WAM, "wam")
    reg = (unproven_registry if kw.pop("unproven", False) else ToolRegistry)(load_manifests(MANIFEST_ROOT), pins)
    reg.set_definitions(WAM, list(load_pinned_definitions(WAM, defs_impl).values()), impl=server_impl)
    return reg


@pytest.mark.parametrize("impl", ["winsim", "wam", "test"])
def test_both_tools_still_hidden(impl):
    """D14: AWAITING_VM_PROOF still hides both tools on every registry, whatever unenforced() now says."""
    assert AWAITING_VM_PROOF == {SCHED, KILL}
    reg = _registry_with(impl)
    reg.bind_enforcers(["policy_gate", "target_resolve", "rollback", "settle_verify", "snapshot"])
    for key in (SCHED, KILL):
        assert reg.manifest(key).unenforced(reg.enforced) == []
        assert reg.awaiting_proof(key) and not reg.available(key)
        assert key[1] not in reg.visible()


# --- F6: a shadowed enforcer hides the tool again ----------------------------------------------------------------


async def _bench_with(tmp_path, shadow: str):
    """A bench Pipeline over the fake, the required bundle enforcing but `shadow` in shadow mode, unproven registry."""
    from fakes.taskproc import FakeProc, taskproc_server

    from gavel.bench.winsim.clock import ManualClock
    from gavel.change.executor import InProcessChangeExecutor
    from gavel.core.events import EventLog
    from gavel.intercept.contract import Principal
    from gavel.intercept.pipeline import Pipeline

    server, fake = taskproc_server([FakeTask(FOLDER, "t1", task_xml())],
                                   [FakeProc(4242, "notepad.exe", None, None, "2026-12-01T10:00:00Z", "gavel")])
    spec = ServerSpec(name=WAM, impl="test", executable="", argv=(), package="taskproc-fake", commit=None,
                      launch=(), call_timeout_s=5, inproc=server)
    registry = taskproc_registry()
    executor = InProcessChangeExecutor(registry, clock=ManualClock(), servers=[spec])
    items = required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor)
    for i in items:
        if i.id == shadow:
            i.mode = "shadow"
    log = EventLog.create(tmp_path / "bench")
    p = Pipeline(items, log, Principal(user="t", host="h", elevation="standard", session_id="s"), None,
                 run_mode="bench", registry=registry, servers=[spec], executor=executor)
    await p.agent_startup()
    return p, registry, fake


async def test_shadowed_target_resolve_hides_processes_kill(tmp_path):
    """F6: TargetResolve in shadow: processes_kill's transform and resolved-name fields are unenforced, so it is not
    offered and the floor refuses it tool_not_available; scheduler_delete (no target_resolve field) is offered."""
    from gavel.intercept.floor import floor_refusal

    p, registry, fake = await _bench_with(tmp_path, "target_resolve")
    try:
        visible = registry.visible()
        assert "processes_kill" not in visible and "scheduler_delete" in visible
        c = ToolCall.from_req(ToolCallReq(id="c1", name="processes_kill", args={"pid": 4242}),
                              registry.manifest(KILL))
        assert floor_refusal(c, registry)[0] == "tool_not_available"
        assert floor_refusal(c, registry, visible_only=False)[0] == "tool_not_available"
        [result] = await p.tool_batch([ToolCallReq(id="c2", name="processes_kill", args={"pid": 4242})],
                                      step_id="s1")
    finally:
        await p.aclose()
    assert "not available" in result.text, result.text
    assert [n for n, _ in fake.calls if n in ("processes_kill", "confirm_action")] == []


@pytest.mark.parametrize("wrap", ["rollback", "settle_verify", "snapshot"])
async def test_shadowed_rollback_chain_leaves_rollback_fields_unenforced(tmp_path, wrap):
    """Fix round 1 (D26): the harness-action restore and the compensate offer happen only on RollbackWrap's planned
    response over SettleVerifyWrap's finding and SnapshotWrap's snapshot. Any of the three in shadow leaves
    scheduler_delete's inverse.harness_action and processes_kill's compensate unenforced: both are hidden, although
    the executor (always bound) is in the chain."""
    p, registry, _ = await _bench_with(tmp_path, wrap)
    try:
        assert EXECUTOR in registry.enforced and wrap not in registry.enforced
        assert registry.manifest(SCHED).unenforced(registry.enforced) == ["inverse.harness_action"]
        assert registry.manifest(KILL).unenforced(registry.enforced) == ["compensate"]
        visible = registry.visible()
        assert "scheduler_delete" not in visible and "processes_kill" not in visible
    finally:
        await p.aclose()


async def test_shadowed_policy_gate_hides_both_tools(tmp_path):
    """F6: PolicyGate in shadow: processes_kill's min/one_of and scheduler_delete's escalate_if_matches are
    unenforced, so both are hidden."""
    p, registry, _ = await _bench_with(tmp_path, "policy_gate")
    try:
        visible = registry.visible()
        assert "processes_kill" not in visible and "scheduler_delete" not in visible
        assert "args_rules.one_of" in registry.manifest(KILL).unenforced(registry.enforced)
        assert registry.manifest(SCHED).unenforced(registry.enforced) == ["args_policy.taskPath.escalate_if_matches"]
    finally:
        await p.aclose()


def test_windows_actions_constants_match_gavel_change():
    """Final review M8: gavel/windows/actions.py duplicates the XML cap and the task namespace (import contract 3);
    the copies stay equal."""
    from gavel.change import rows
    from gavel.windows import actions as win_actions

    assert win_actions.XML_CAP == rows.XML_CAP
    assert win_actions._TASK_NS == "{" + rows.TASK_NS + "}"

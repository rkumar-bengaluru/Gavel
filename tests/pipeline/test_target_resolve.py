"""TargetResolve, snapshot identity against the approved preview and the dispatch precheck (M4b-1 Task 8; D7, D8,
D26, F1, F6, F32, P14, P17), over the tasks-and-processes fake with the required bundle enforcing."""

from __future__ import annotations

import json

import pytest
from fakes.taskproc import FakeProc, FakeTask, recreate_task, swap_process, taskproc_rig

from gavel.change.rows import is_critical_name, run_precheck
from gavel.core import kinds
from gavel.intercept.builtin.target_resolve import TargetResolve
from gavel.intercept.contract import (
    Deny,
    DispatchRefused,
    Hook,
    InterceptContext,
    Principal,
    ToolCall,
    Transform,
)
from gavel.models.base import ToolCallReq
from gavel.policies import shipped_lists

T0 = "2026-12-01T10:00:00.1234567Z"
T1 = "2026-12-01T11:00:00.7654321Z"
KILL = "processes_kill"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")


def notepad(pid: int = 4242, start: str = T0, name: str = "notepad.exe") -> FakeProc:
    return FakeProc(pid, name, "C:\\Windows\\notepad.exe", f"{name} C:\\a.txt", start, "gavel")


TWO_NOTEPADS = [notepad(), notepad(4243)]
SIX_NOTEPADS = [notepad(4242 + n) for n in range(6)]


def decisions(rig, interceptor: str | None = None) -> list[dict]:
    return [e.payload for e in rig.log.events if e.kind == kinds.DECISION_MADE
            and (interceptor is None or e.payload["interceptor"] == interceptor)]


def kinds_of(rig) -> list[str]:
    return [e.kind for e in rig.log.events]


async def test_name_resolves_to_one_pid_and_escalates(tmp_path):
    rig = await taskproc_rig(tmp_path, [], [notepad(), notepad(5000, name="calc.exe")])
    try:
        [result] = await rig.batch((KILL, {"name": "notepad"}))
    finally:
        await rig.pipeline.aclose()
    tr = next(d for d in decisions(rig, "target_resolve@1") if d["verdict"] == "Transform")
    assert (tr["reason"], tr["effective"]) == ("name_to_pids", "Escalate")
    card = rig.approvals.cards[0]
    assert card.preview == {"transformed_args": {"pid": 4242}}
    assert card.evidence["target"] == 'process 4242 "notepad.exe" (C:\\Windows\\notepad.exe)'
    assert "Owner gavel" in card.evidence["now"] and card.evidence["collateral"] == "not assessed"
    assert len(rig.approvals.cards) == 1  # the re-chain on {pid} reuses the token: never asked twice
    assert rig.sent(KILL) == [{"pid": 4242}]  # by pid, through the confirm flow
    assert [t for t, _ in rig.fake.calls if t in ("pending_actions", "confirm_action")] == \
        ["pending_actions", "confirm_action"]
    assert result.verification == "verified" and not result.is_error, result.text
    assert rig.procs[0].alive is False and rig.procs[1].alive is True


@pytest.mark.parametrize("procs,reason", [([], "no_target"), (TWO_NOTEPADS, "name_matches_many"),
                                          (SIX_NOTEPADS, "name_matches_many")])  # P14
async def test_name_resolution_denials(tmp_path, procs, reason):
    rig = await taskproc_rig(tmp_path, [], [FakeProc(p.pid, p.name, p.path, p.cmdline, p.start_time, p.owner)
                                            for p in procs])
    try:
        [result] = await rig.batch((KILL, {"name": "notepad"}))
    finally:
        await rig.pipeline.aclose()
    assert [d["reason"] for d in decisions(rig, "target_resolve@1")] == [reason]
    assert rig.sent(KILL) == [] and not rig.approvals.cards
    assert kinds.LEDGER_OPENED not in kinds_of(rig)
    if reason == "name_matches_many":
        for p in procs:
            assert f"\n{p.pid} notepad.exe" in result.text
    else:
        assert result.text == "No running process matches name 'notepad'."


async def test_six_way_match_lists_pids_not_max_targets(tmp_path):
    rig = await taskproc_rig(tmp_path, [], list(SIX_NOTEPADS))
    try:
        [result] = await rig.batch((KILL, {"name": "notepad"}))
    finally:
        await rig.pipeline.aclose()
    assert [d["reason"] for d in decisions(rig, "target_resolve@1")] == ["name_matches_many"]
    lines = result.text.splitlines()
    assert lines[0].startswith("'notepad' matches 6 processes")
    assert lines[1:] == [f"{p.pid} notepad.exe" for p in SIX_NOTEPADS]


def test_name_matches_many_truncates_at_twenty():
    from gavel.intercept.builtin.target_resolve import _many

    text = _many("n", [{"pid": n, "name": "n.exe"} for n in range(25)], KILL)
    assert text.splitlines()[1:] == [f"{n} n.exe" for n in range(20)] + ["and 5 more"]


def test_name_matches_many_sanitises_names():
    """F32: the names come from the machine: bidi and control characters are shown as shown_ascii shows them (a
    synthetic resolver: the fake's name match, like the real probe's, returns only names equal to the query)."""
    import asyncio

    from fakes.taskproc import taskproc_registry

    from gavel.intercept.floor import shown_ascii

    registry = taskproc_registry()
    evil = "notepad\u202egpj\x1b[31m.exe"
    rows = [{"pid": 4242, "name": evil}, {"pid": 4243, "name": "notepad.exe"}]
    verdict = asyncio.run(TargetResolve(_Resolver(rows), registry).evaluate(_ctx(_kill_call(registry, name="notepad"))))
    assert isinstance(verdict, Deny) and verdict.reason == "name_matches_many"
    text = verdict.model_message
    assert "\u202e" not in text and "\x1b" not in text
    assert f"\n4242 {shown_ascii(evil)}\n4243 notepad.exe" in text and shown_ascii(evil) == "notepad?gpj?[31m.exe"


class _Resolver:
    def __init__(self, rows):
        self.rows = rows

    async def resolve_processes(self, target, *, step_id):
        return self.rows


def _ctx(tool: ToolCall) -> InterceptContext:
    return InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="s", seq=0, mode="live", principal=PRINCIPAL,
                            actor="model", on_behalf_of="tester", tool=tool)


def _kill_call(registry, **args) -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id="c1", name=KILL, args=args), registry.manifest(("windows-admin-mcp", KILL)))


def test_max_targets_enforced_with_synthetic_resolver():
    """P14: a name matching several is denied first, so max_targets is reachable only from a resolver returning
    more rows than declared for a name-less (pid) target."""
    import asyncio

    from fakes.taskproc import taskproc_registry

    registry = taskproc_registry()
    rows = [{"pid": 4242, "name": "notepad.exe"} for _ in range(6)]
    verdict = asyncio.run(TargetResolve(_Resolver(rows), registry).evaluate(_ctx(_kill_call(registry, pid=4242))))
    assert isinstance(verdict, Deny) and verdict.reason == "max_targets"
    ok = asyncio.run(TargetResolve(_Resolver(rows[:1]), registry).evaluate(_ctx(_kill_call(registry, pid=4242))))
    assert ok is None
    by_name = asyncio.run(TargetResolve(_Resolver(rows[:1]), registry).evaluate(
        _ctx(_kill_call(registry, name="notepad"))))
    assert isinstance(by_name, Transform) and by_name.semantic and by_name.reason == "name_to_pids"
    assert by_name.patch == [{"op": "remove", "path": "/name"}, {"op": "add", "path": "/pid", "value": 4242}]


def test_critical_name_layers_agree():
    """P17: TargetResolve and the precheck use the one function, rows.is_critical_name."""
    import asyncio

    from fakes.taskproc import taskproc_registry

    registry = taskproc_registry()
    lists = shipped_lists()
    for name in ("LSASS.EXE", "lsass", "Lsass.exe", " csrss.exe"):
        assert is_critical_name(name, lists)
        verdict = asyncio.run(TargetResolve(_Resolver([{"pid": 600, "name": name}]), registry).evaluate(
            _ctx(_kill_call(registry, pid=600))))
        assert isinstance(verdict, Deny) and verdict.reason == "critical_process", name
    for name in ("notepad.exe", "lsass.exe.bak", "mylsass"):
        assert not is_critical_name(name, lists)
    assert is_critical_name(None, lists)  # fail closed

    from gavel.change.types import SnapshotRef

    call = _kill_call(registry, pid=600)
    key = f"process:600@{T0}"
    snap = SnapshotRef("r", {key: {"pid": 600, "name": "LSASS.EXE", "path": None, "start_time": T0, "alive": True}},
                       (), False, {}, [])
    got = asyncio.run(run_precheck(call, snap, None, elevated=True, lists=lists))
    assert got is not None and got[0] == "critical_process"


@pytest.mark.parametrize("by", ["pid", "name"])
async def test_resolved_name_casefold_and_exe(tmp_path, by):
    rig = await taskproc_rig(tmp_path, [], [FakeProc(600, "LSASS.EXE", "C:\\Windows\\System32\\lsass.exe", None, T0,
                                                     "SYSTEM")])
    try:
        args = {"pid": 600} if by == "pid" else {"name": "lsass"}
        [result] = await rig.batch((KILL, args))
    finally:
        await rig.pipeline.aclose()
    assert [d["reason"] for d in decisions(rig, "target_resolve@1")] == ["critical_process"]
    assert "critical system process" in result.text and rig.sent(KILL) == [] and not rig.approvals.cards


async def test_pid_swapped_between_approval_and_snapshot(tmp_path):
    """F1: for a call by pid, proc_snapshot is read 1st by TargetResolve (in the gate chain, before approval), 2nd
    by the preview (with proc_alive, for the card), and 3rd by the snapshot after approval. A pid call has no
    transform, so there is no re-chain read. The swap lands before the 3rd read."""
    calc = FakeProc(4242, "calc.exe", "C:\\Windows\\calc.exe", "calc.exe", T1, "gavel")
    rig = await taskproc_rig(tmp_path, [], [notepad()], swap_before_snapshot=swap_process(3, calc))
    try:
        [result] = await rig.batch((KILL, {"pid": 4242}))
    finally:
        await rig.pipeline.aclose()
    assert 'process 4242 "notepad.exe"' in rig.approvals.cards[0].evidence["target"]  # what the human approved
    pre = decisions(rig, "precheck@1")
    assert [(d["reason"], d["verdict"]) for d in pre] == [("target_changed", "Deny")]
    seen = kinds_of(rig)
    assert kinds.SNAPSHOT_TAKEN not in seen and kinds.LEDGER_OPENED not in seen
    assert rig.sent(KILL) == [] and result.text == "the target changed after you approved it"


async def test_pid_reuse_refused_at_precheck(tmp_path):
    """The snapshot saw 4242@T0; before dispatch the fake restarts pid 4242 at T1 (proc_alive: preview 1,
    snapshot 2, precheck 3)."""
    calc = FakeProc(4242, "calc.exe", "C:\\Windows\\calc.exe", "calc.exe", T1, "gavel")
    rig = await taskproc_rig(tmp_path, [], [notepad()],
                             swap_before_snapshot=swap_process(3, calc, "sim_probe_proc_alive"))
    try:
        [result] = await rig.batch((KILL, {"pid": 4242}))
    finally:
        await rig.pipeline.aclose()
    assert [d["reason"] for d in decisions(rig, "precheck@1")] == ["target_changed"]
    seen = kinds_of(rig)
    assert kinds.SNAPSHOT_TAKEN in seen and kinds.LEDGER_OPENED not in seen
    assert rig.sent(KILL) == []
    assert result.text == "process 4242 is no longer the process that was approved"


async def test_task_recreated_between_approval_and_snapshot(tmp_path):
    """F1, at the executor (scheduler_delete stays hidden until VM proof, D14): the same path and name, other
    Actions."""
    from fakes.taskproc import task_xml

    other = FakeTask("\\gavel\\", "t1", task_xml(command="C:\\evil.exe"))
    rig = await taskproc_rig(tmp_path, [FakeTask("\\gavel\\", "t1", task_xml())], [],
                             recreate_before_snapshot=recreate_task(2, other))
    try:
        c = ToolCall.from_req(ToolCallReq(id="c1", name="scheduler_delete", args={"taskPath": "\\gavel\\",
                                                                                  "taskName": "t1"}),
                              rig.pipeline.registry.manifest(("windows-admin-mcp", "scheduler_delete")))
        pv = await rig.executor.preview(c, step_id="s")
        with pytest.raises(DispatchRefused) as e:
            await rig.executor.snapshot(c, pv, step_id="s")
    finally:
        await rig.pipeline.aclose()
    assert (e.value.reason, e.value.model_message) == ("target_changed", "the target changed after you approved it")
    assert [d["reason"] for d in decisions(rig, "precheck@1")] == ["target_changed"]
    assert kinds.SNAPSHOT_TAKEN not in kinds_of(rig)


async def test_snapshot_without_approved_preview_refused(tmp_path):
    rig = await taskproc_rig(tmp_path, [], [notepad()])
    try:
        c = _kill_call(rig.pipeline.registry, pid=4242)
        with pytest.raises(DispatchRefused, match="target_changed"):
            await rig.executor.snapshot(c, None, step_id="s")
    finally:
        await rig.pipeline.aclose()


def test_processes_kill_fields_all_enforced():
    """D26: with the full chain bound (the required bundle enforcing), processes_kill declares nothing unenforced."""
    from fakes.taskproc import taskproc_registry

    from gavel.change.executor import InProcessChangeExecutor
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.bundle import required_interceptors

    registry = taskproc_registry()
    m = registry.manifest(("windows-admin-mcp", KILL))
    items = required_interceptors(registry, Budgets(tokens=1), BudgetState(), InProcessChangeExecutor(registry))
    registry.bind_enforcers(i.id for i in items)
    assert m.unenforced(registry.enforced) == []
    assert registry.available(("windows-admin-mcp", KILL))
    sched = registry.manifest(("windows-admin-mcp", "scheduler_delete"))
    assert sched.unenforced(registry.enforced) == []  # the rollback, settle_verify and snapshot wraps enforce the inverse
    registry.bind_enforcers(i.id for i in items if i.id != "target_resolve")  # shadowed or absent: hidden (F6)
    assert sorted(m.unenforced(registry.enforced)) == ["args_rules.deny_resolved_names", "args_rules.max_targets",
                                                       "transform"]


async def test_precheck_refuses_unresolved_name(tmp_path):
    """F6: as if TargetResolve had been skipped, a by-name kill reaches the executor's dispatch."""
    rig = await taskproc_rig(tmp_path, [], [notepad()])
    try:
        c = _kill_call(rig.pipeline.registry, name="notepad")

        async def send(hook):
            raise AssertionError("never sent")

        with pytest.raises(DispatchRefused) as e:
            await rig.executor.dispatch(c, None, None, send, step_id="s")
    finally:
        await rig.pipeline.aclose()
    assert e.value.reason == "unresolved_name"
    assert kinds.LEDGER_OPENED not in kinds_of(rig) and rig.sent(KILL) == []


async def test_precheck_reapplies_resolved_name_deny(tmp_path):
    """F6: an approved pid whose snapshot row name is LSASS.exe (TargetResolve shadowed) is refused at dispatch."""
    rig = await taskproc_rig(tmp_path, [], [FakeProc(600, "LSASS.exe", None, None, T0, "SYSTEM")])
    try:
        c = _kill_call(rig.pipeline.registry, pid=600)
        pv = await rig.executor.preview(c, step_id="s")
        snap = await rig.executor.snapshot(c, pv, step_id="s")

        async def send(hook):
            raise AssertionError("never sent")

        with pytest.raises(DispatchRefused) as e:
            await rig.executor.dispatch(c, None, snap, send, step_id="s")
    finally:
        await rig.pipeline.aclose()
    assert e.value.reason == "critical_process"
    assert [d["reason"] for d in decisions(rig, "precheck@1")] == ["critical_process"]
    assert kinds.LEDGER_OPENED not in kinds_of(rig) and rig.sent(KILL) == []


async def test_running_task_refused_at_precheck(tmp_path):
    from fakes.taskproc import task_xml

    task = FakeTask("\\gavel\\", "t1", task_xml())
    rig = await taskproc_rig(tmp_path, [task], [])
    try:
        c = ToolCall.from_req(ToolCallReq(id="c1", name="scheduler_delete", args={"taskPath": "\\gavel\\",
                                                                                  "taskName": "t1"}),
                              rig.pipeline.registry.manifest(("windows-admin-mcp", "scheduler_delete")))
        pv = await rig.executor.preview(c, step_id="s")
        snap = await rig.executor.snapshot(c, pv, step_id="s")
        task.running = 1  # started after the snapshot, before dispatch

        async def send(hook):
            raise AssertionError("never sent")

        with pytest.raises(DispatchRefused) as e:
            await rig.executor.dispatch(c, None, snap, send, step_id="s")
    finally:
        await rig.pipeline.aclose()
    assert (e.value.reason, e.value.model_message) == (
        "task_running", "task is running; deleting it does not stop the running instance")
    assert [d["reason"] for d in decisions(rig, "precheck@1")] == ["task_running"]
    assert kinds.LEDGER_OPENED not in kinds_of(rig) and rig.sent("scheduler_delete") == []


async def test_processes_kill_confirm_flow_matches_fork_params(tmp_path):
    """R5: the fork stores a pid-only kill as {pid, force, resolvedPids: [pid]} (no name): the flow confirms it."""
    rig = await taskproc_rig(tmp_path, [], [notepad()])
    try:
        [result] = await rig.batch((KILL, {"pid": 4242, "force": True}))
    finally:
        await rig.pipeline.aclose()
    assert rig.sent("confirm_action") and rig.sent("cancel_action") == []
    assert result.verification == "verified", result.text
    assert rig.sent(KILL) == [{"pid": 4242, "force": True}] and rig.procs[0].alive is False


async def test_pending_entry_with_other_resolved_pids_cancels(tmp_path):
    """R5: a pending entry whose resolvedPids is not [pid] does not match: the flow cancels it."""
    rig = await taskproc_rig(tmp_path, [], [notepad()])
    original = rig.fake.processes_kill

    async def widened(args):
        out = await original(args)
        cid = json.loads(out.content[0].text)["confirmationId"]
        tool, params, preview, execute = rig.fake.pending[cid]
        rig.fake.pending[cid] = (tool, {**params, "resolvedPids": [4242, 4243]}, preview, execute)
        return out

    rig.fake.handlers[KILL] = widened
    try:
        [result] = await rig.batch((KILL, {"pid": 4242}))
    finally:
        await rig.pipeline.aclose()
    assert rig.sent("confirm_action") == [] and rig.sent("cancel_action")
    assert rig.procs[0].alive is True
    assert result.is_error


def test_live_run_refuses_without_target_resolve():
    """D7, F19: target_resolve is in the required bundle: absent, off, another class or shadowed in a live run, the
    run refuses to start; shadow is allowed in replay and bench."""
    from fakes.taskproc import taskproc_registry

    from gavel.change.executor import InProcessChangeExecutor
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.bundle import REQUIRED_BUNDLE, BundleMissing, check_bundle, required_interceptors

    assert REQUIRED_BUNDLE["target_resolve"] is TargetResolve
    registry = taskproc_registry()
    items = required_interceptors(registry, Budgets(tokens=1), BudgetState(), InProcessChangeExecutor(registry))
    check_bundle(items, "live")
    with pytest.raises(BundleMissing) as e:
        check_bundle([i for i in items if i.id != "target_resolve"], "live")
    assert e.value.missing == ["target_resolve"]
    (tr,) = [i for i in items if i.id == "target_resolve"]
    for mode, run_mode, ok in (("shadow", "live", False), ("off", "bench", False), ("shadow", "bench", True),
                               ("shadow", "replay", True)):
        tr.mode = mode
        if ok:
            check_bundle(items, run_mode)
        else:
            with pytest.raises(BundleMissing):
                check_bundle(items, run_mode)

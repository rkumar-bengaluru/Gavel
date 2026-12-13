"""Task and process resources in the executor (M4b-1 Task 7; D9-D11, F7, F10, P1, P12), over the test fake.

Every task or process test calls `preview` first, with the same step and call id, before `snapshot` (P12): Task 8
refuses a task or process snapshot without the approved preview."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest
from change_fixtures import PRINCIPAL, live
from fakes.taskproc import FakeProc, FakeTask, taskproc_registry, taskproc_server
from rich.console import Console

from gavel.approval.cards import build_card
from gavel.approval.cli import CLIApprovalPort
from gavel.bench.winsim.clock import ManualClock
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.rows import TASK_NS, task_xml_fields, xml_core_hash
from gavel.change.types import DispatchResult, ProbeError
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.builtin.snapshot import TARGET_SET_CHANGED, SnapshotWrap
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, InterceptContext, ToolCall, ToolOutcome, TransportResult
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.tools.servers import ServerSpec

WAM = "windows-admin-mcp"
FIXTURE = Path(__file__).parent / "fixtures" / "task_export_real.xml"
START = "2026-12-01T10:00:00.1234567Z"


def task_xml(command: str = "C:\\x.exe", arguments: str = "/q", user: str = "gavel",
             level: str = "LeastPrivilege") -> str:
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{TASK_NS}">
  <RegistrationInfo><URI>\\gavel\\t1</URI></RegistrationInfo>
  <Triggers><TimeTrigger><StartBoundary>2026-01-01T00:00:00</StartBoundary></TimeTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{user}</UserId><RunLevel>{level}</RunLevel></Principal></Principals>
  <Settings><Enabled>true</Enabled></Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command><Arguments>{arguments}</Arguments></Exec></Actions>
</Task>"""


DOCTYPE_XML = '<?xml version="1.0"?><!DOCTYPE t [<!ELEMENT t ANY>]><t/>'
ENTITY_XML = '<?xml version="1.0"?><t><!ENTITY x "y"></t>'
NO_ACTIONS_XML = re.sub(r"<Actions.*?</Actions>", "", task_xml(), flags=re.DOTALL)
NO_PRINCIPAL_XML = task_xml().replace(
    '<Principals><Principal id="Author"><UserId>gavel</UserId><RunLevel>LeastPrivilege</RunLevel></Principal>'
    "</Principals>", "")
UN_NAMESPACED_XML = task_xml().replace(f' xmlns="{TASK_NS}"', "")


@dataclasses.dataclass
class Fake:
    pipeline: Pipeline
    executor: InProcessChangeExecutor
    log: EventLog
    fake: object
    tasks: list[FakeTask]
    procs: list[FakeProc]


async def fake_live(tmp_path: Path, *, xml: str | None = None, noop: bool = False, running: int = 0) -> Fake:
    tasks = [FakeTask("\\gavel\\", "t1", xml if xml is not None else task_xml(), running=running,
                      next_run="2026-12-15T03:00:00Z")]
    procs = [FakeProc(4242, "notepad.exe", "C:\\Windows\\notepad.exe", "notepad.exe C:\\a.txt", START, "gavel")]
    server, fake = taskproc_server(tasks, procs, noop=noop)
    spec = ServerSpec(name=WAM, impl="test", executable="", argv=(), package="taskproc-fake", commit=None,
                      launch=(), call_timeout_s=5, inproc=server)
    registry = taskproc_registry()
    log = EventLog.create(tmp_path / "fake")
    executor = InProcessChangeExecutor(registry, clock=ManualClock())
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor), log, PRINCIPAL, None,
        registry=registry, servers=[spec], executor=executor,
    )
    await pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": pipeline.fingerprint()}}})
    await pipeline.agent_startup()
    return Fake(pipeline, executor, log, fake, tasks, procs)


def call(registry, name: str, call_id: str = "c1", **args) -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id=call_id, name=name, args=args), registry.manifest((WAM, name)))


def delete(f: Fake, call_id: str = "c1") -> ToolCall:
    return call(f.pipeline.registry, "scheduler_delete", call_id, taskPath="\\gavel\\", taskName="t1")


def kill(f: Fake, call_id: str = "c1") -> ToolCall:
    return call(f.pipeline.registry, "processes_kill", call_id, pid=4242)


async def _confirmed(f: Fake, tool: str, args: dict) -> str:
    """Send the tool and confirm it on the fake directly (no Gavel path: the executor's verify is under test)."""
    import json

    first = await f.fake.call(tool, args)
    cid = json.loads(first.content[0].text)["confirmationId"]
    return (await f.fake.call("confirm_action", {"confirmationId": cid})).content[0].text


# --- preview and snapshot ------------------------------------------------------------------------------------


async def test_scheduler_delete_preview_and_snapshot(tmp_path):
    f = await fake_live(tmp_path)
    try:
        c = delete(f)
        pv = await f.executor.preview(c, step_id="s")
        assert pv.text == (
            "Delete scheduled task \\gavel\\t1. State: Ready. Next run: 2026-12-15T03:00:00Z.\n"
            "Action: C:\\x.exe /q. Runs as: gavel (LeastPrivilege).\n"
            "Restore is available from the exported XML (stored credentials will NOT be restored).")
        assert "Action: C:\\x.exe /q. Runs as: gavel (LeastPrivilege)." in pv.text
        assert pv.facts["xml_core_hash"] == xml_core_hash(task_xml()) and pv.undo == ()
        snap = await f.executor.snapshot(c, pv, step_id="s")
    finally:
        await f.pipeline.aclose()
    assert list(snap.scope) == ["task:\\gavel\\t1"] and snap.scope["task:\\gavel\\t1"]["exists"] is True
    row = snap.scope["task:\\gavel\\t1"]
    assert row["xml"] == task_xml() and row["xml_core_hash"] == pv.facts["xml_core_hash"]
    assert (row["running_instances"], row["state"]) == (0, "Ready")
    assert snap.reversible is False and snap.inverse == ()  # the harness-action restore lands in Task 9
    reads = [e.payload["tool"] for e in f.log.events if e.kind == kinds.TOOL_DISPATCHED
             and e.payload.get("reason") == "probe"]
    assert reads[:4] == ["sim_probe_task_exists", "sim_probe_task_info", "sim_probe_task_export_xml",
                         "sim_probe_task_running_instances"]


async def test_processes_kill_preview_by_pid(tmp_path):
    f = await fake_live(tmp_path)
    try:
        c = kill(f)
        pv = await f.executor.preview(c, step_id="s")
        snap = await f.executor.snapshot(c, pv, step_id="s")
    finally:
        await f.pipeline.aclose()
    assert pv.text == (f"Terminate process 4242 notepad.exe (C:\\Windows\\notepad.exe), started {START}, owner gavel.\n"
                       "Command line: notepad.exe C:\\a.txt.\nThis cannot be undone.")
    assert list(snap.scope) == [f"process:4242@{START}"]
    assert snap.scope[f"process:4242@{START}"] == {
        "pid": 4242, "name": "notepad.exe", "path": "C:\\Windows\\notepad.exe", "cmdline": "notepad.exe C:\\a.txt",
        "start_time": START, "owner": "gavel", "alive": True}
    assert pv.facts["start_time"] == START and snap.reversible is False


async def test_missing_task_or_process_fails_closed(tmp_path):
    f = await fake_live(tmp_path)
    try:
        f.tasks.clear()
        with pytest.raises(ProbeError, match="no such task"):
            await f.executor.preview(delete(f), step_id="s")
        f.procs[0].alive = False
        with pytest.raises(ProbeError):
            await f.executor.preview(kill(f), step_id="s")
    finally:
        await f.pipeline.aclose()
    assert not [e for e in f.log.events if e.kind in (kinds.PREVIEW_GENERATED, kinds.SNAPSHOT_TAKEN)]


# --- verify -------------------------------------------------------------------------------------------------


async def _verify(f: Fake, c: ToolCall, text: str, outcome: str = "returned"):
    pv = await f.executor.preview(c, step_id="s")
    snap = await f.executor.snapshot(c, pv, step_id="s")
    out = await _confirmed(f, c.name, dict(c.args)) if text == "confirm" else text
    d = DispatchResult(TransportResult(out, False, {}, outcome=outcome), 0, "k", "dispatched", snap)
    return await f.executor.verify(c, d, snap, step_id="s"), out


async def test_verify_task_deleted(tmp_path):
    f = await fake_live(tmp_path)
    try:
        finding, out = await _verify(f, delete(f), "confirm")
    finally:
        await f.pipeline.aclose()
    assert out == "Task 't1' deleted successfully." and f.tasks == []
    assert (finding.outcome, finding.certainty, finding.diff) == ("verified", "exact", [])
    done = next(e for e in f.log.events if e.kind == kinds.VERIFICATION_COMPLETED)
    assert done.payload["effects"] == [
        {"resource": "task:\\gavel\\t1", "field": "exists", "equals": False},
        {"resource": "task:\\gavel\\t1", "field": "running_instances", "equals": 0}]

    g = await fake_live(tmp_path / "noop", noop=True)  # the fake reports success and deletes nothing
    try:
        finding, out = await _verify(g, delete(g), "confirm")
    finally:
        await g.pipeline.aclose()
    assert out == "Task 't1' deleted successfully." and len(g.tasks) == 1
    assert (finding.outcome, finding.certainty) == ("mismatch", "exact")  # strong consistency: one read decides
    assert finding.diff == [{"path": "task:\\gavel\\t1.exists", "expected": False, "observed": True}]


async def test_strong_settle_is_final_only_when_the_transport_returned(tmp_path):
    """Fix round 1 (I1, design 6.5): a task delete is synchronous and WAM replies only after the cmdlet exits, so a
    returned reply makes one read final. After a timeout the cmdlet may still be running (a late commit): the
    still-present task must give unknown at the deadline, never mismatch (which would drive a rollback)."""
    for outcome, noop, want in (("timeout", True, "unknown"), ("returned", True, "mismatch"),
                                ("returned", False, "verified"), ("timeout", False, "verified")):
        f = await fake_live(tmp_path / f"{outcome}-{noop}", noop=noop)
        try:
            finding, _ = await _verify(f, delete(f), "confirm", outcome)
        finally:
            await f.pipeline.aclose()
        assert (finding.outcome, finding.certainty) == (want, "exact"), (outcome, noop)
        polls = [e for e in f.log.events if e.kind == kinds.SETTLE_POLLED]
        if want == "unknown":  # polled to the 5 s deadline, never closed on the first read
            assert len(polls) > 1 and polls[-1].payload["clock_reads"][-1] >= 5


async def test_verify_process_gone(tmp_path):
    f = await fake_live(tmp_path)
    try:
        finding, out = await _verify(f, kill(f), "confirm")
    finally:
        await f.pipeline.aclose()
    assert out == "Terminated: notepad.exe (PID 4242)." and f.procs[0].alive is False
    assert (finding.outcome, finding.diff) == ("verified", [])
    assert finding.expected == {f"process:4242@{START}.alive": False}


# --- SnapshotWrap (P1) ---------------------------------------------------------------------------------------


def _ctx(c: ToolCall) -> InterceptContext:
    return InterceptContext(hook=Hook.WRAP_TOOL, run_id="r", step_id="s", seq=0, mode="live", principal=PRINCIPAL,
                            actor="harness", on_behalf_of="tester", tool=c)


async def _through_wrap(executor, c: ToolCall) -> tuple[ToolOutcome, bool]:
    reached = []

    async def call_next(ctx):
        reached.append(ctx.snapshot_ref)
        return ToolOutcome(status="unknown")

    out = await SnapshotWrap(executor).around(_ctx(c), call_next)
    return out, bool(reached)


async def test_approved_task_and_process_calls_reach_the_snapshot(tmp_path):
    f = await fake_live(tmp_path)
    try:
        for c in (delete(f), kill(f, "c2")):
            await f.executor.preview(c, step_id="s")  # approved against this preview
            out, reached = await _through_wrap(f.executor, c)
            assert reached and out.error != TARGET_SET_CHANGED, c.name
            assert f.executor.snapshot_for("s", c.id) is not None
    finally:
        await f.pipeline.aclose()

    lv = await live(tmp_path / "svc")  # a service call still compares running_dependents
    try:
        from change_fixtures import call as svc_call

        c = svc_call(lv.pipeline.registry, "services_stop", {"name": "Spooler"})
        pv = await lv.executor.preview(c, step_id="s")
        lv.executor._previews[("s", c.id, c.args_hash)] = dataclasses.replace(
            pv, facts={**pv.facts, "running_dependents": ["Fax"]})
        out, reached = await _through_wrap(lv.executor, c)
    finally:
        await lv.pipeline.aclose()
    assert out.error == TARGET_SET_CHANGED and not reached


# --- task XML (D10, F10) ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("xml", [DOCTYPE_XML, ENTITY_XML, "x" * (256 * 1024 + 1)])
def test_unsafe_task_xml_refused(xml):
    with pytest.raises(ProbeError, match="unsafe xml"):
        task_xml_fields(xml)
    with pytest.raises(ProbeError, match="unsafe xml"):
        xml_core_hash(xml)


def test_task_xml_fields_reads_namespaced_xml():
    assert task_xml_fields(task_xml()) == {"actions": "C:\\x.exe /q", "principal": "gavel (LeastPrivilege)"}
    two = task_xml().replace("</Exec>", "</Exec><Exec><Command>b.exe</Command></Exec>")
    assert task_xml_fields(two)["actions"] == "C:\\x.exe /q; b.exe"
    group = task_xml().replace("<UserId>gavel</UserId><RunLevel>LeastPrivilege</RunLevel>",
                               "<GroupId>S-1-5-32-545</GroupId>")
    assert task_xml_fields(group)["principal"] == "S-1-5-32-545"


async def test_bidi_in_task_action_is_escaped_on_card(tmp_path):
    evil = "C:\\a\u202egpj.exe"
    f = await fake_live(tmp_path, xml=task_xml(command=evil))
    try:
        c = delete(f)
        pv = await f.executor.preview(c, step_id="s")
    finally:
        await f.pipeline.aclose()
    assert evil in pv.text  # the preview keeps the machine's text; the card escapes it
    console = Console(record=True, width=400)
    CLIApprovalPort(console, input_fn=lambda _p: "r").render(build_card(c, [], preview=pv))
    out = console.export_text()
    assert "\u202e" not in out
    assert "Action: C:\\a\\u202egpj.exe /q." in out
    assert 'Target     task "\\gavel\\t1"' in out


def test_real_export_fixture_hashes_actions():
    xml = FIXTURE.read_text(encoding="utf-8")
    fields = task_xml_fields(xml)
    assert fields["actions"] and fields["principal"]
    h = xml_core_hash(xml)
    start, end = xml.index("<Actions"), xml.index("</Actions>")
    body = xml[xml.index(">", start) + 1:end]
    changed = xml[:xml.index(">", start) + 1] + body.replace("<Exec>", "<Exec><Arguments>/gavel-test</Arguments>", 1) \
        + xml[end:]
    assert changed != xml and xml_core_hash(changed) != h
    assert xml_core_hash(xml) == h  # deterministic


@pytest.mark.parametrize("xml,why", [(NO_ACTIONS_XML, "no actions"), (NO_PRINCIPAL_XML, "no principal"),
                                     (UN_NAMESPACED_XML, "no actions")])
def test_missing_actions_or_principal_refused(xml, why):
    assert "<Task" in xml
    with pytest.raises(ProbeError, match=why):
        task_xml_fields(xml)
    with pytest.raises(ProbeError, match=why):  # never a hash over nothing
        xml_core_hash(xml)


# --- the ledger target (F7) ---------------------------------------------------------------------------------


async def _opened_target(executor, log: EventLog, c: ToolCall) -> str | None:
    pv = await executor.preview(c, step_id="s")
    snap = await executor.snapshot(c, pv, step_id="s")

    async def send(hook):
        return TransportResult("ok", False, {}), 0

    await executor.dispatch(c, None, snap, send, step_id="s")
    return next(e for e in reversed(log.events) if e.kind == kinds.LEDGER_OPENED).payload["target"]


async def test_ledger_target_is_the_resource_key(tmp_path):
    f = await fake_live(tmp_path)
    try:
        assert await _opened_target(f.executor, f.log, delete(f)) == "task:\\gavel\\t1"
        assert await _opened_target(f.executor, f.log, kill(f, "c2")) == f"process:4242@{START}"
    finally:
        await f.pipeline.aclose()
    lv = await live(tmp_path / "svc")
    try:
        from change_fixtures import call as svc_call

        c = svc_call(lv.pipeline.registry, "services_stop", {"name": "Spooler"})
        assert await _opened_target(lv.executor, lv.log, c) == "Spooler"  # unchanged
    finally:
        await lv.pipeline.aclose()

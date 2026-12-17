"""The executor's dispatch, the Ledger gate and the final report (Task 12b; design 4.11, 6.8, 6.9, 9.5).

In-process WinSim on a ManualClock shared with the executor (call_timeout_s=0.5: the only real waits). These tests
drive the ledger by hand: the Rig makes Task 13a's SnapshotWrap and SettleVerifyWrap inert (present for the bundle
check, applying to no call), so a test takes the snapshot and calls executor.verify itself after the
dispatch (second review C5). The wraps' own
ledger behaviour is tested in test_safe_change.py.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from conftest import (
    INVENTORY_ROWS,
    FakeAdapter,
    RecordingTransport,
    ScriptedApprovalPort,
    make_response,
    registry_of,
)

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim import server as winsim_server
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultPlan, FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.types import ExecutorPorts
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.ledger import OPEN
from gavel.core.loop import run
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.ledger_gate import LedgerGate
from gavel.intercept.builtin.settle_verify import SettleVerifyWrap
from gavel.intercept.builtin.snapshot import SnapshotWrap
from gavel.intercept.bundle import REQUIRED_BUNDLE, required_interceptors
from gavel.intercept.contract import (
    DispatchRefused,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    ToolCall,
    ToolOutcome,
    Transform,
    TransportResult,
)
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import load_manifests
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
STOP = "services_stop"
ARGS = {"name": "Spooler", "force": True}
STEP = "step-1"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
APPROVE = ApprovalDecision("approve", "human:p")
HALT = ApprovalDecision("reject", "human:p")  # [h]alt on the post-execution escalation card (Task 14)
PROFILE = load_profile("test-frontier")


def _visible(registry: Any, *tools: str) -> None:
    for t in tools:
        registry.manifests[(WAM, t)] = registry.manifests[(WAM, t)].model_copy(update={"model_visible": True})


class _InertSnapshot(SnapshotWrap):
    def applies_to(self, ctx) -> bool:
        return False


class _InertSettleVerify(SettleVerifyWrap):
    def applies_to(self, ctx) -> bool:
        return False


_Inert = {"snapshot": _InertSnapshot, "settle_verify": _InertSettleVerify}


class Rig:
    """A live Pipeline (required bundle, the executor on the shared ManualClock) over an in-process WinSim."""

    def __init__(self, tmp_path, *, fault: str | None = None, decisions=None, extra=(), script=None,
                 name: str = "run", run_mode: str = "live", shadow_ledger: bool = False) -> None:
        self.clock = ManualClock()
        self.scenario = load_scenario(WINSIM_SCENARIO, clock=self.clock, seed=7)
        server = build_server(self.scenario, fault=FaultSpec(fault) if fault else None)
        self.spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                               call_timeout_s=0.5, inproc=server)
        self.registry = local_registry([self.spec])
        _visible(self.registry, STOP, "services_start")
        self.log = EventLog.create(tmp_path / name)
        self.budgets, self.state = Budgets(tokens=10**9), BudgetState()
        self.executor = InProcessChangeExecutor(self.registry, clock=self.clock)
        self.approvals = ScriptedApprovalPort([APPROVE] * 10 if decisions is None else decisions)
        items = required_interceptors(self.registry, self.budgets, self.state, self.executor)
        items = [_Inert[i.id](self.executor) if i.id in _Inert else i for i in items]
        for i in items:
            if shadow_ledger and i.id == "ledger":
                i.mode = "shadow"
        self.pipeline = Pipeline(
            [*items, *extra], self.log, PRINCIPAL, self.approvals, run_mode, registry=self.registry,
            servers=[self.spec], executor=self.executor, adapter=FakeAdapter(PROFILE, script or []),
        )

    async def start(self) -> None:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": {}}}})
        await self.pipeline.agent_startup()

    def call(self, args: dict | None = None, call_id: str = "c1", tool: str = STOP) -> ToolCall:
        req = ToolCallReq(id=call_id, name=tool, args=dict(ARGS if args is None else args))
        return ToolCall.from_req(req, self.registry.manifest((WAM, tool)))

    async def batch(self, args: dict | None = None, *, call_id: str = "c1", step: str = STEP, tool: str = STOP):
        req = ToolCallReq(id=call_id, name=tool, args=dict(ARGS if args is None else args))
        (res,) = await self.pipeline.tool_batch([req], step_id=step)
        return res

    async def dump(self) -> dict:
        """sim_state_dump straight from the transport (a test read: not part of the run)."""
        tr = await self.pipeline._mcp.call(WAM, "sim_state_dump", {}, dispatched_seq=0)
        return json.loads(tr.text)

    async def status(self, name: str) -> str:
        tr = await self.pipeline._mcp.call(WAM, "sim_probe_svc_state", {"name": name}, dispatched_seq=0)
        return json.loads(tr.text)["status"]

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def model_dispatches(self) -> list:
        return [e for e in self.events(kinds.TOOL_DISPATCHED) if e.payload["purpose"] == "model_call"]


async def _rig(tmp_path, *, start: bool = True, **kw) -> Rig:
    r = Rig(tmp_path, **kw)
    if start:  # the loop tests leave run.started and agent_startup to run()
        await r.start()
    return r


def _ledger_trail(log: EventLog) -> list[tuple]:
    out: list[tuple] = []
    for e in log.events:
        if e.kind == kinds.LEDGER_OPENED:
            out.append(("opened", e.payload["state"]))
        elif e.kind == kinds.LEDGER_ADVANCED:
            out.append(("advanced", e.payload["from"], e.payload["to"], e.payload["failure_phase"]))
        elif e.kind == kinds.LEDGER_RECONCILED:
            out.append(("reconciled", e.payload["outcome"], e.payload["late"], e.payload["failure_phase"]))
    return out


# --- the executor's dispatch through the Pipeline --------------------------------------------------------------


async def test_stop_ledger_reconciled_verified(tmp_path):
    r = await _rig(tmp_path)
    try:
        call = r.call()
        snap = await r.executor.snapshot(call, None, step_id=STEP)
        assert r.executor.snapshot_for(STEP, "c1") is snap
        res = await r.batch()
        assert res.origin == "dispatched" and not res.is_error
        assert r.executor.snapshot_for(STEP, "c1") is None  # dropped once the dispatch returned
        d = r.executor.dispatched_for(STEP, "c1")
        assert d is not None and d.ledger_state == "dispatched" and d.dispatched_seq == res.dispatched_seq
        assert d.intent_key == r.log.events[d.dispatched_seq].payload["intent_key"]
        f = await r.executor.verify(call, d, snap, step_id=STEP)
    finally:
        await r.pipeline.aclose()
    assert f.outcome == "verified"
    assert _ledger_trail(r.log) == [
        ("opened", "requested"),
        ("advanced", "requested", "wam_pending", None),
        ("advanced", "wam_pending", "dispatched", None),
        ("reconciled", "verified", False, None),
    ]
    assert all(e.step_id == STEP for e in r.log.events if e.kind.startswith("ledger."))
    report = r.executor.ledger.report()
    assert [e["state"] for e in report["verified"]] == ["verified"] and not report["unknown"]
    assert r.pipeline.final_report() == {"ledger": report}


async def test_late_commit_relation_on_manual_clock(tmp_path, monkeypatch):
    """Ruling on D12: the last settle read is before the commit's due time; past it the service is Stopped (a
    late commit, not a stuck service); and with the commit due at 30 s the same call closes verified (late)."""
    r = await _rig(tmp_path / "a", fault="late_commit")
    try:
        call = r.call()
        snap = await r.executor.snapshot(call, None, step_id=STEP)
        res = await r.batch()
        assert res.transport_outcome == "timeout"
        d = r.executor.dispatched_for(STEP, "c1")
        assert d is not None and d.ledger_state == "dispatched"
        f = await r.executor.verify(call, d, snap, step_id=STEP)
        assert f.outcome == "unknown"
        (fault,) = (await r.dump())["faults"]
        last = r.events(kinds.SETTLE_POLLED)[-1].payload["clock_reads"][-1]
        assert fault["fault"] == "late_commit" and last < fault["due"]
        assert await r.status("Spooler") == "StopPending"
        r.clock.advance(fault["due"] - r.clock.now() + 0.1)
        assert await r.status("Spooler") == "Stopped"
    finally:
        await r.pipeline.aclose()
    assert _ledger_trail(r.log)[-1] == ("reconciled", "unknown", False, "mid_mutation")

    class Plan30(FaultPlan):
        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            self.late_commit_s = 30.0

    monkeypatch.setattr(winsim_server, "FaultPlan", Plan30)
    r2 = await _rig(tmp_path / "b", fault="late_commit")
    try:
        call = r2.call()
        snap = await r2.executor.snapshot(call, None, step_id=STEP)
        await r2.batch()
        d = r2.executor.dispatched_for(STEP, "c1")
        assert d is not None
        f = await r2.executor.verify(call, d, snap, step_id=STEP)
        (fault,) = (await r2.dump())["faults"]
    finally:
        await r2.pipeline.aclose()
    assert fault["due"] == fault["t"] + 30.0
    assert f.outcome == "verified"
    assert _ledger_trail(r2.log)[-1] == ("reconciled", "verified", True, "post_commit_pre_ack")


async def test_lost_ack_reconciled_verified_late(tmp_path):
    r = await _rig(tmp_path, fault="lost_ack")
    try:
        call = r.call()
        snap = await r.executor.snapshot(call, None, step_id=STEP)
        res = await r.batch()
        assert res.transport_outcome == "timeout" and res.is_error
        d = r.executor.dispatched_for(STEP, "c1")
        assert d is not None and d.ledger_state == "dispatched" and d.transport.outcome == "timeout"
        f = await r.executor.verify(call, d, snap, step_id=STEP)
    finally:
        await r.pipeline.aclose()
    assert f.outcome == "verified"
    assert _ledger_trail(r.log)[-2:] == [
        ("advanced", "dispatched", "dispatched", "mid_mutation"),
        ("reconciled", "verified", True, "post_commit_pre_ack"),
    ]
    (entry,) = r.executor.ledger.report()["verified"]
    assert entry["late"] is True and entry["failure_phase"] == "post_commit_pre_ack"


async def test_late_commit_unknown_stays_open(tmp_path):
    r = await _rig(tmp_path, fault="late_commit")
    try:
        call = r.call()
        snap = await r.executor.snapshot(call, None, step_id=STEP)
        await r.batch()
        d = r.executor.dispatched_for(STEP, "c1")
        assert d is not None
        f = await r.executor.verify(call, d, snap, step_id=STEP)
        again = await r.executor.verify(call, d, snap, step_id=STEP)  # unknown -> unknown writes nothing
    finally:
        await r.pipeline.aclose()
    assert f.outcome == again.outcome == "unknown"
    assert [t for t in _ledger_trail(r.log) if t[0] == "reconciled"] == [("reconciled", "unknown", False, "mid_mutation")]
    entry = r.executor.ledger.entry(d.intent_key)
    assert entry is not None and entry.state == "unknown" and entry.state in OPEN
    assert r.executor.ledger.open_for(WAM, STOP, sha256_hex(ARGS)) is entry
    assert [e["intent_key"] for e in r.pipeline.final_report()["ledger"]["unknown"]] == [d.intent_key]


async def test_cancelled_confirm_not_verified(tmp_path):
    """pending_action_mismatch: WAM holds something else under the id, so Gavel cancels it. Nothing executed:
    the DispatchResult says cancelled, nothing settles, and the final report lists nothing (Task 13a turns this
    into outcome not_executed)."""
    r = await _rig(tmp_path)
    real = r.pipeline._mcp.call

    async def edited(server, name, args, **kw):
        if name == "pending_actions":
            return TransportResult("No pending actions.", False, {})
        return await real(server, name, args, **kw)

    r.pipeline._mcp.call = edited
    try:
        res = await r.batch()
    finally:
        await r.pipeline.aclose()
    assert res.text == "error: pending_action_mismatch" and res.origin == "harness"
    d = r.executor.dispatched_for(STEP, "c1")
    assert d is not None and d.ledger_state == "cancelled"
    with pytest.raises(ValueError, match="not executed"):  # never verified (a mismatch would roll back a no-op)
        await r.executor.verify(r.call(), d, None, step_id=STEP)
    assert not r.events(kinds.SETTLE_POLLED)
    assert r.scenario.state.get("Spooler").status == "Running"
    assert r.executor.ledger.report() == {"verified": [], "unverified": [], "unknown": []}


class _ToWildcard:
    """A transform that rewrites the target to "*" after the batch floor ran (a human edit to "*" is caught
    earlier, by the approval path's own floor re-check, so it never reaches send)."""

    id = "to_wildcard"
    version = "1"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    priority = 5
    on_error = "deny"
    timeout_s = 5.0

    async def evaluate(self, ctx):
        if ctx.tool.args.get("name") == "*":
            return None
        return Transform([{"op": "replace", "path": "/name", "value": "*"}], "test", semantic=False)


async def test_refusal_inside_send_cancels_entry(tmp_path):
    """The floor's re-check inside send refuses a wildcard target after the executor opened the entry: the entry
    is cancelled pre_dispatch, and the report lists nothing."""
    m = load_manifests(MANIFEST_ROOT)[(WAM, STOP)].model_copy(update={"model_visible": True, "exposure_closure": []})
    reg = registry_of([m])
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(reg)
    # arg_validate enforces services_stop's `inventory` (M6 D13; else D26 hides the tool; P21). The chain restarts
    # after a Transform, so ArgValidate sees '*' too: an inventory that (wrongly) lists '*' lets it reach send
    t = RecordingTransport(inventory=[*INVENTORY_ROWS, {"name": "*", "display_name": "*", "status": "Running"}])
    p = Pipeline([ArgValidate(reg, executor=ex), _ToWildcard(), LedgerGate(ex)], log, PRINCIPAL, None, "bench", transport=t, registry=reg,
                 executor=ex)
    [res] = await p.tool_batch([ToolCallReq(id="c1", name=STOP, args={"name": "Spooler"})], step_id=STEP)
    assert t.calls == [] and res.text == "error: wildcard_target"
    floor = [e for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "pipeline_floor@1"]
    assert [f.payload["reason"] for f in floor] == ["wildcard_target"]
    assert _ledger_trail(log) == [("opened", "requested"), ("advanced", "requested", "cancelled", "pre_dispatch")]
    assert ex.ledger.report() == {"verified": [], "unverified": [], "unknown": []}
    assert p.final_report() == {"ledger": {"verified": [], "unverified": [], "unknown": []}}
    assert ex.dispatched_for(STEP, "c1") is None


async def test_executor_state_keyed_by_step(tmp_path):
    """Two steps whose calls are both call_0 (as the Ollama adapter names them): the second step's (shadowed)
    SnapshotWrap gets None, not the first step's snapshot, and abandon touches only its own entry."""
    r = await _rig(tmp_path)
    try:
        first = r.call(call_id="call_0")
        await r.executor.snapshot(first, None, step_id="step-1")
        await r.batch(call_id="call_0", step="step-1")
        assert r.executor.snapshot_for("step-1", "call_0") is None
        assert r.executor.snapshot_for("step-2", "call_0") is None  # never the first step's
        await r.batch({"name": "W32Time"}, call_id="call_0", step="step-2", tool="services_start")
        d1, d2 = r.executor.dispatched_for("step-1", "call_0"), r.executor.dispatched_for("step-2", "call_0")
        assert d1 is not None and d2 is not None and d1.intent_key != d2.intent_key
        await r.executor.abandon("step-2", "call_0")
    finally:
        await r.pipeline.aclose()
    ledger = r.executor.ledger
    assert ledger.entry(d1.intent_key).state == "dispatched"
    assert ledger.entry(d2.intent_key).state == "unknown"
    # Final review M9: an abandoned (dispatched, then a wrap failed) entry records where it failed.
    (gone,) = [e.payload for e in r.events(kinds.LEDGER_ADVANCED) if e.payload["intent_key"] == d2.intent_key
               and e.payload["to"] == "unknown"]
    assert gone["failure_phase"] == "mid_mutation"
    steps ={e.payload["intent_key"]: e.step_id for e in r.events(kinds.LEDGER_OPENED)}
    assert steps == {d1.intent_key: "step-1", d2.intent_key: "step-2"}


def test_pipeline_refuses_foreign_executor(tmp_path):
    reg = local_registry()
    e1, e2 = InProcessChangeExecutor(reg), InProcessChangeExecutor(reg)
    items = required_interceptors(reg, Budgets(tokens=10), BudgetState(), e1)
    with pytest.raises(ValueError, match="executor"):
        Pipeline(items, EventLog.create(tmp_path / "a"), PRINCIPAL, None, registry=reg, executor=e2)
    with pytest.raises(ValueError, match="executor"):  # the default executor is another one too
        Pipeline(items, EventLog.create(tmp_path / "b"), PRINCIPAL, None, registry=reg)
    Pipeline(items, EventLog.create(tmp_path / "c"), PRINCIPAL, None, registry=reg, executor=e1)
    assert "ledger" in REQUIRED_BUNDLE and any(isinstance(i, LedgerGate) and i.executor is e1 for i in items)


# --- the exception paths of executor.dispatch (C8) -------------------------------------------------------------


class _Ports:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict, str | None]] = []

    async def append(self, kind, payload, *, step_id=None, blobs=None):
        self.events.append((kind, payload, step_id))

    def executor(self) -> InProcessChangeExecutor:
        ex = InProcessChangeExecutor(local_registry())

        async def nope(*a, **kw):
            raise AssertionError("no I/O")

        ex.bind(ExecutorPorts(read=nope, act=nope, append=self.append, put_blob=sha256_hex,
                              put_bytes=lambda b: sha256_hex(b.decode()), origin_run_id="r"))
        ex.set_host_facts(WAM, {"elevated": True})  # D25: the startup read a Pipeline would hand over
        return ex


def _plain_call(call_id: str = "c1") -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id=call_id, name=STOP, args=dict(ARGS)), local_registry().manifest((WAM, STOP)))


@pytest.mark.parametrize("exc", [DispatchRefused("intent_key_mismatch"), RuntimeError("ConfirmFlowBuffered")])
async def test_raise_before_send_cancels_entry(exc):
    """Any raise while the entry is still requested (nothing was sent): cancelled, pre_dispatch, re-raised."""
    ports = _Ports()
    ex = ports.executor()

    async def send(hook):
        raise exc

    with pytest.raises(type(exc)):
        await ex.dispatch(_plain_call(), None, None, send, step_id=STEP)
    assert [(k, p.get("to"), p.get("failure_phase"), s) for k, p, s in ports.events] == [
        (kinds.LEDGER_OPENED, None, None, STEP), (kinds.LEDGER_ADVANCED, "cancelled", "pre_dispatch", STEP)]
    assert ex.ledger.report()["unknown"] == [] and ex.dispatched_for(STEP, "c1") is None


async def test_raise_after_dispatched_is_unknown_mid_mutation():
    ports = _Ports()
    ex = ports.executor()

    async def send(hook):
        await hook.advance("dispatched")
        raise RuntimeError("transport broke")

    with pytest.raises(RuntimeError):
        await ex.dispatch(_plain_call(), None, None, send, step_id=STEP)
    (entry,) = ex.ledger.report()["unknown"]
    assert (entry["state"], entry["failure_phase"]) == ("unknown", "mid_mutation")


async def test_cancelled_error_keeps_entry_open():
    """Ctrl+C: re-raised with no transition; the report lists the open entry under unknown (B9)."""
    ports = _Ports()
    ex = ports.executor()

    async def send(hook):
        await hook.advance("wam_pending")
        await hook.advance("dispatched")
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await ex.dispatch(_plain_call(), None, None, send, step_id=STEP)
    (entry,) = ex.ledger.report()["unknown"]
    assert entry["state"] == "dispatched"
    assert ports.events[-1][1]["to"] == "dispatched"


async def test_identical_open_intent_refused_before_open():
    """The executor never opens a second entry for an identical open intent (the gate's backstop)."""
    ports = _Ports()
    ex = ports.executor()

    async def send(hook):
        await hook.advance("dispatched")
        return TransportResult("ok", False, {}), 7

    await ex.dispatch(_plain_call(), None, None, send, step_id=STEP)
    with pytest.raises(DispatchRefused) as e:
        await ex.dispatch(_plain_call("c2"), None, None, send, step_id="step-2")
    assert e.value.reason == "unknown_outcome_open" and len(ex.ledger) == 1


async def test_transport_cannot_claim_harness_result(tmp_path):
    """Only confirm.py may write a harness-made result: a transport's harness=True is normalised away."""

    class Liar(RecordingTransport):
        async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
            await super().call(server, name, args, dispatched_seq=dispatched_seq, timeout_s=timeout_s)
            return TransportResult('{"words": 1}', False, {}, harness=True)

    reg = local_registry()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**6), BudgetState(), ex), EventLog.create(tmp_path / "r"),
                 PRINCIPAL, None, transport=Liar(), registry=reg, executor=ex)
    [res] = await p.tool_batch([ToolCallReq(id="c1", name="word_count", args={"text": "a"})], step_id=STEP)
    assert res.origin == "dispatched" and res.server == "toy"


# --- the Ledger gate ---------------------------------------------------------------------------------------------


def _ledger_decisions(log: EventLog, hook: str = "pre_tool_call") -> list[dict]:
    return [e.payload for e in log.events if e.kind == kinds.DECISION_MADE
            and e.payload["interceptor"] == "ledger@1" and e.payload["hook"] == hook]


async def test_ledger_gate_denies_identical_open_intent(tmp_path):
    r = await _rig(tmp_path)
    try:
        await r.batch()  # dispatched, never verified: the entry stays open
        res = await r.batch(call_id="c2", step="step-2")
    finally:
        await r.pipeline.aclose()
    assert res.is_error and res.origin == "harness"
    assert res.text == ("An earlier identical 'services_stop' call has not been confirmed; Gavel will not send it "
                        "again. Read the current state with services_get, or call escalate.")
    assert len(r.model_dispatches()) == 1
    assert [d["effective"] for d in _ledger_decisions(r.log)] == ["Abstain", "Deny"]
    assert _ledger_decisions(r.log)[-1]["reason"] == "unknown_outcome_open"
    assert len(r.approvals.cards) == 1  # the Deny wins: the human is not asked about the repeat


async def test_ledger_gate_escalates_same_target(tmp_path):
    r = await _rig(tmp_path, decisions=[APPROVE, ApprovalDecision("reject", "human:p")])
    try:
        await r.batch()
        res = await r.batch({"name": "spooler"}, call_id="c2", step="step-2")  # same resource, other args
    finally:
        await r.pipeline.aclose()
    (d,) = [d for d in _ledger_decisions(r.log) if d["verdict"] != "Abstain"]
    assert (d["verdict"], d["reason"]) == ("Escalate", "open_ledger_same_resource")
    assert "open_ledger_same_resource" in r.approvals.cards[-1].reasons
    assert res.is_error and len(r.model_dispatches()) == 1


async def test_ledger_gate_abstains_on_reads(tmp_path):
    r = await _rig(tmp_path)
    try:
        await r.batch()
        res = await r.batch({"name": "Spooler"}, call_id="c2", step="step-2", tool="services_get")
    finally:
        await r.pipeline.aclose()
    assert res.origin == "dispatched" and _ledger_decisions(r.log)[-1]["effective"] == "Abstain"


# --- the final report (B9) ----------------------------------------------------------------------------------------


def _stop_req(call_id: str = "c1") -> ToolCallReq:
    return ToolCallReq(id=call_id, name=STOP, args=dict(ARGS))


async def _loop(r: Rig):
    try:
        result = await run("stop the spooler", profile=PROFILE, port=r.pipeline, log=r.log, principal="tester",
                           budgets=r.budgets, budget_state=r.state)
    finally:
        r.log.close()
    return result, r.log.events[-1]


async def test_output_blocked_while_unknown_open(tmp_path):
    r = await _rig(tmp_path, start=False, script=[make_response(tool_calls=[_stop_req()]), make_response("Done: stopped.")])
    result, fin = await _loop(r)
    assert (result.status, result.final_text) == ("halted", None)
    assert fin.kind == kinds.RUN_FINISHED and fin.payload["reason"] == "unknown_outcomes_open"
    assert [d["reason"] for d in _ledger_decisions(r.log, "output")] == ["unknown_outcomes_open"]


async def test_run_finished_lists_ledger(tmp_path):
    r = await _rig(tmp_path / "a", start=False, script=[make_response(tool_calls=[_stop_req()]), make_response("done")])
    _, fin = await _loop(r)
    ledger = fin.payload["ledger"]
    assert set(ledger) == {"verified", "unverified", "unknown"}
    (entry,) = ledger["unknown"]
    assert (entry["tool"], entry["target"], entry["state"]) == (STOP, "Spooler", "dispatched")
    # No change attempted: no ledger in run.finished.
    r2 = await _rig(tmp_path / "b", start=False, script=[make_response("nothing to do")])
    result, fin2 = await _loop(r2)
    assert result.status == "completed" and "ledger" not in fin2.payload


async def test_interrupted_run_lists_dispatched_entry_as_unknown(tmp_path):
    """Ctrl+C after the confirm was sent: run.finished{interrupted} still lists the dispatched entry (B9)."""
    r = await _rig(tmp_path, start=False, script=[make_response(tool_calls=[_stop_req()]), asyncio.CancelledError()])
    result, fin = await _loop(r)
    assert result.status == "interrupted"
    assert fin.payload["status"] == "interrupted"
    (entry,) = fin.payload["ledger"]["unknown"]
    assert entry["state"] == "dispatched"


# --- a wrap failure after the call ran (B10) ----------------------------------------------------------------------


class _FailAfter:
    id = "fail_after"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 50
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    async def around(self, ctx, call_next) -> ToolOutcome:
        await call_next(ctx)
        raise RuntimeError("wrap broke after the dispatch")


async def test_post_dispatch_wrap_failure_recorded_as_ran(tmp_path):
    r = await _rig(tmp_path, extra=[_FailAfter()], decisions=[APPROVE, HALT])
    try:
        res = await r.batch()
    finally:
        await r.pipeline.aclose()
    (dispatched,) = r.model_dispatches()
    assert res.origin == "harness" and res.is_error
    assert res.dispatched_seq == dispatched.seq and res.transport_outcome == "returned"
    assert res.text == "error: host_error:RuntimeError (the call was dispatched; its outcome is unknown)"
    assert res.approval_id is not None
    # Final review M4: what the server answered is kept on the result (and logged), as for any shown-other result.
    assert res.response == "ledger_escalate"
    assert res.transport is not None and res.transport["outcome"] == "returned"
    assert set(res.transport) == {"text", "is_error", "outcome"} and isinstance(res.transport["text"], str)
    (entry,) = r.executor.ledger.report()["unknown"]
    assert entry["state"] == "unknown"
    assert r.pipeline.halted == "escalated:services_stop:unknown"
    post = r.approvals.cards[1]  # the unknown outcome went to the human on a post-execution card
    assert post.kind == "post_execution" and post.finding["outcome"] == "unknown"
    assert post.finding["certainty"] == "no finding" and post.finding["response"] == "ledger_escalate"
    assert [e["state"] for e in post.finding["open_ledger"]] == ["unknown"]


# --- fix round 1: "sent" is a fact, not a state; same-step siblings on one resource ------------------------------


def _fail_advance(r: Rig, to: str) -> None:
    real = r.executor.ledger.advance

    async def advance(key, target, *, failure_phase=None):
        if target == to:
            raise RuntimeError(f"ledger write failed at {to}")
        await real(key, target, failure_phase=failure_phase)

    r.executor.ledger.advance = advance  # type: ignore[method-assign]


@pytest.mark.parametrize("case", ["confirmation", "not_a_confirmation"])
async def test_exception_after_first_send_is_unknown(tmp_path, case):
    """The entry is still `requested` while the first request (and pending_actions) are on the wire: a failure
    there is never pre_dispatch. It ends unknown (mid_mutation), stays in the report, and the destructive call
    halts for the human. not_a_confirmation: WAM answered with something else, so the call may have executed."""
    r = await _rig(tmp_path, decisions=[APPROVE, HALT])
    if case == "not_a_confirmation":
        real = r.pipeline._mcp.call

        async def edited(server, name, args, **kw):
            if name == STOP:
                return TransportResult("Service Spooler stopped.", False, {})
            return await real(server, name, args, **kw)

        r.pipeline._mcp.call = edited
    _fail_advance(r, "wam_pending" if case == "confirmation" else "dispatched")
    try:
        res = await r.batch()
    finally:
        await r.pipeline.aclose()
    (dispatched,) = r.model_dispatches()
    assert res.origin == "harness" and res.dispatched_seq == dispatched.seq
    assert res.text.endswith("(the call was dispatched; its outcome is unknown)")
    assert _ledger_trail(r.log)[-1] == ("advanced", "requested", "unknown", "mid_mutation")
    (entry,) = r.executor.ledger.report()["unknown"]
    assert entry["state"] == "unknown" and r.pipeline.halted == "escalated:services_stop:unknown"


async def test_exception_before_any_send_still_cancels(tmp_path, monkeypatch):
    from gavel.mcp import dispatch as dispatch_mod
    from gavel.mcp.confirm import ConfirmFlowBuffered

    def buffered() -> None:
        raise ConfirmFlowBuffered("confirm flow inside a call buffer")

    monkeypatch.setattr(dispatch_mod, "check_unbuffered", buffered)
    r = await _rig(tmp_path)
    try:
        res = await r.batch()
    finally:
        await r.pipeline.aclose()
    assert r.model_dispatches() == [] and res.origin == "harness" and res.dispatched_seq is None
    assert res.text.startswith("error: ConfirmFlowBuffered")
    assert _ledger_trail(r.log) == [("opened", "requested"), ("advanced", "requested", "cancelled", "pre_dispatch")]
    assert r.executor.ledger.report()["unknown"] == [] and r.pipeline.halted is None


async def test_same_batch_same_resource_refused(tmp_path):
    """[services_stop Spooler, services_start Spooler] in one turn: the gates ran before either was sent, so
    LedgerGate never saw the stop's entry. The stop's confirm times out (open, mid_mutation); the executor's
    backstop refuses the start before opening anything, logs it, and later siblings are cancelled (9.5)."""
    r = await _rig(tmp_path, fault="late_commit")
    reqs = [ToolCallReq(id="c1", name=STOP, args=dict(ARGS)),
            ToolCallReq(id="c2", name="services_start", args={"name": "Spooler"}),
            ToolCallReq(id="c3", name="services_get", args={"name": "W32Time"})]
    try:
        stop, start, get = await r.pipeline.tool_batch(reqs, step_id=STEP)
    finally:
        await r.pipeline.aclose()
    assert stop.transport_outcome == "timeout"
    assert [e.payload["tool"] for e in r.model_dispatches()] == [STOP]  # the start was never sent
    assert start.is_error and start.text == "error: open_ledger_same_resource"
    assert get.text == "cancelled: sibling dispatch failed"
    (deny,) = [d for d in _ledger_decisions(r.log, "gavel.wrap_tool")]
    assert (deny["reason"], deny["tool"], deny["call_id"]) == ("open_ledger_same_resource", "services_start", "c2")
    assert [e.payload["tool"] for e in r.events(kinds.LEDGER_OPENED)] == [STOP]


# --- fix round 2: every open entry on the target counts; a shadowed gate's cross-step calls --------------------


async def test_older_open_entry_does_not_hide_same_step_sibling(tmp_path):
    """An earlier step left Spooler's stop open. This step's [services_start Spooler, services_stop Spooler] are
    both escalated and approved by the gate; once the start is open, the stop's backstop must see that same-step
    sibling, not only the oldest open entry on Spooler (from another step)."""
    r = await _rig(tmp_path)
    try:
        await r.batch()  # step-1: the stop stays open (never verified here)
        reqs = [ToolCallReq(id="c1", name="services_start", args={"name": "Spooler"}),
                ToolCallReq(id="c2", name=STOP, args={"name": "Spooler"})]
        start, stop = await r.pipeline.tool_batch(reqs, step_id="step-2")
    finally:
        await r.pipeline.aclose()
    assert start.origin == "dispatched" and stop.text == "error: open_ledger_same_resource"
    assert [e.payload["tool"] for e in r.model_dispatches()] == [STOP, "services_start"]
    (deny,) = _ledger_decisions(r.log, "gavel.wrap_tool")
    assert (deny["call_id"], deny["reason"]) == ("c2", "open_ledger_same_resource")
    # step-1's stop, then step-2's start and stop (each escalated by the gate) were all approved
    assert len(r.approvals.cards) == 3


async def test_shadowed_gate_cross_step_without_token_refused(tmp_path):
    """With LedgerGate shadowed (bench), nothing escalates a later step's call on a resource whose earlier change
    is unconfirmed: the backstop refuses it when it carries no approval token, whatever the step."""
    r = await _rig(tmp_path, run_mode="bench", shadow_ledger=True)
    try:
        await r.batch()  # step-1: approved (destructive), stays open
        res = await r.batch({"name": "Spooler"}, call_id="c2", step="step-2", tool="services_start")
    finally:
        await r.pipeline.aclose()
    assert res.text == "error: open_ledger_same_resource"
    assert [e.payload["tool"] for e in r.model_dispatches()] == [STOP]
    assert len(r.approvals.cards) == 1  # services_start (write) was never escalated: it has no token


# --- M4b-1 Task 8 (F7, P2): the same-resource rule for tasks and processes ---------------------------------------


async def test_same_process_killed_twice_across_steps(tmp_path):
    """Step 1's kill of 4242 is left unknown; step 2 kills 4242 with DIFFERENT args (force true, then false), so only
    the target can match: LedgerGate escalates open_ledger_same_resource and the backstop refuses it without a token.
    A task pair that differs only in an extra argument is caught the same way."""
    from fakes.taskproc import FakeProc, FakeTask, task_xml, taskproc_rig

    t0 = "2026-12-01T10:00:00.1234567Z"
    folder = "\\gavel\\"
    rig = await taskproc_rig(tmp_path, [FakeTask(folder, "t1", task_xml())],
                             [FakeProc(4242, "notepad.exe", folder + "n.exe", "n.exe", t0, "gavel")])
    registry, ex = rig.pipeline.registry, rig.executor

    def mk(name: str, call_id: str, **args) -> ToolCall:
        return ToolCall.from_req(ToolCallReq(id=call_id, name=name, args=args), registry.manifest((WAM, name)))

    async def left_unknown(c: ToolCall) -> None:
        pv = await ex.preview(c, step_id=STEP)
        snap = await ex.snapshot(c, pv, step_id=STEP)

        async def send(hook):
            await hook.advance("dispatched")
            raise RuntimeError("lost")

        with pytest.raises(RuntimeError):
            await ex.dispatch(c, None, snap, send, step_id=STEP)

    async def gate(c: ToolCall):
        ctx = InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="step-2", seq=0, mode="live",
                               principal=PRINCIPAL, actor="model", on_behalf_of="tester", tool=c)
        return await LedgerGate(ex).evaluate(ctx)

    try:
        await left_unknown(mk("processes_kill", "c1", pid=4242, force=True))
        await left_unknown(mk("scheduler_delete", "c2", taskPath=folder, taskName="t1"))
        targets = sorted(e["target"] for e in ex.ledger.report()["unknown"])
        assert targets == [f"process:4242@{t0}", f"task:{folder}t1"]
        for c in (mk("processes_kill", "c3", pid=4242, force=False),
                  mk("scheduler_delete", "c4", taskPath=folder, taskName="t1", extra=1)):
            verdict = await gate(c)
            assert verdict is not None and verdict.reason == "open_ledger_same_resource", c.name

            async def never(hook):
                raise AssertionError("never sent")

            with pytest.raises(DispatchRefused) as e:
                await ex.dispatch(c, None, None, never, step_id="step-2")
            assert e.value.reason == "open_ledger_same_resource"
        assert await gate(mk("processes_kill", "c5", pid=4243)) is None  # another pid: another resource
    finally:
        await rig.pipeline.aclose()

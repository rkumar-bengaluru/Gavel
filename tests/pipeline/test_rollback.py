"""RollbackWrap, executor.rollback / receipt and receipts as a new user turn (Task 13b; design 6.6, 6.7, 6.8).

In-process WinSim on a ManualClock shared with the executor (test_safe_change's Rig), the run.started fingerprint
carrying config.port so the same batches replay through ReplayChangeExecutor and the real Dispatcher.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from conftest import make_response
from test_safe_change import PRINCIPAL, PROFILE, START, STEP, STOP, STOP_SPOOLER, WAM, Rig, halt_on_escalation

from gavel.change.replay import ReplayChangeExecutor
from gavel.change.types import RollbackResult
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.render import render
from gavel.intercept.builtin.rollback import RollbackWrap
from gavel.intercept.bundle import REQUIRED_BUNDLE, required_interceptors
from gavel.intercept.contract import DispatchRefused, Finding, Hook, Kind, ToolCall, TransportResult
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import TicketMint
from gavel.models.base import ToolCallReq
from gavel.replay.exact import ReplayApprovalPort, compare_events
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools import local_registry

YOU_MAY = "stop and call escalate(reason) if you cannot make progress"
START_WUAUSERV = (START, {"name": "wuauserv"})


async def _start(r: Rig) -> Rig:
    """run.started with config.port (a replay needs config.port.executor), then agent_startup."""
    await r.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": r.pipeline.fingerprint()}}})
    await r.pipeline.agent_startup()
    return r


def _visible(registry: Any) -> Any:
    for t in (STOP, START):
        registry.manifests[(WAM, t)] = registry.manifests[(WAM, t)].model_copy(update={"model_visible": True})
    return registry


def _force_mismatch(executor: Any, clock: Any, call_id: str = "c1") -> None:
    """A test verifier: the call's finding is mismatch/exact (after its start has settled), its entry closed so."""
    real = executor.verify

    async def verify(call, dispatched, snap, *, step_id, shadow=False):
        if call.id != call_id:
            return await real(call, dispatched, snap, step_id=step_id, shadow=shadow)
        clock.advance(5)  # the start has landed: the target is Running
        await executor.ledger.close(dispatched.intent_key, "mismatch")
        path = f"service:{call.args['name']}.status"
        return Finding(detector="test", certainty="exact", severity="error", expected={path: "Running"},
                       observed={}, diff=[{"path": path, "expected": "Running", "observed": "Stopped"}],
                       settle_attempts=1, outcome="mismatch", recovery_tools=list(call.manifest.recovery_tools),
                       rollback_available=snap is not None and snap.reversible)

    executor.verify = verify


def _restart_fax_after_stop(r: Rig) -> None:
    """A test hook: once the stop has committed, Fax is Running again (outside the call)."""
    real, done = r.pipeline._mcp.call, []

    async def call(server, name, args, **kw):
        out = await real(server, name, args, **kw)
        if name == "confirm_action" and not done:  # WinSim's stop has completed inside the call (ManualClock)
            r.scenario.state.get("Fax").status = "Running"
            done.append(True)  # once
        return out

    r.pipeline._mcp.call = call


def _rollback_dispatches(r: Rig) -> list:
    return [e for e in r.events(kinds.TOOL_DISPATCHED) if e.payload["purpose"] == "rollback"]


def _receipts(r: Rig) -> list[dict]:
    return [e.payload["receipt"]["gavel_receipt"] for e in r.events(kinds.RECEIPT_EMITTED)]


async def _live_run(r: Rig, task: str) -> None:
    result = await run(task, profile=PROFILE, port=r.pipeline, log=r.log, principal="tester", budgets=r.budgets,
                       budget_state=r.state)
    r.log.close()
    assert result.status in ("completed", "halted"), r.log.events[-1].payload


async def _replay(tmp_path, live: Rig, task: str, *, patch=None) -> Any:
    """The same run through a replay Pipeline over the recording: the real Dispatcher and wraps, the RecordedAdapter
    and RecordedTransport, the recorded clocks (as replay_exact builds it, with the test's visible registry)."""
    recorded = live.log.events
    registry = _visible(local_registry([live.spec]))
    executor = ReplayChangeExecutor(registry, recorded)
    if patch is not None:
        patch(executor)
    approvals = ReplayApprovalPort(recorded)
    mint, check = recorded_token_clocks(recorded)
    log = EventLog.create(tmp_path / "replay")
    budgets, state = Budgets(tokens=10**9), BudgetState()
    p = Pipeline(
        required_interceptors(registry, budgets, state, executor), log, PRINCIPAL, approvals, "replay", clock=mint,
        dispatch_clock=check, registry=registry, servers=[live.spec], recorded=recorded, recorded_blobs=live.log.blobs,
        origin_run_id=live.log.run_id, executor=executor, id_source=approvals.next_id,
        adapter=RecordedAdapter(recorded, live.log.blobs, PROFILE),
    )
    await run(task, profile=PROFILE, port=p, log=log, principal="tester", budgets=budgets, budget_state=state,
              mode="replay")
    log.close()
    assert p.replay_divergence is None, p.replay_divergence
    assert executor.clock.divergence is None, executor.clock.divergence  # settle and the restore's clock reads
    return compare_events(recorded, log.events)


# --- the scenario faults ------------------------------------------------------------------------------------------


async def test_mismatch_destructive_rolls_back_then_escalates(tmp_path):
    """silent_drop: Spooler keeps running, so nothing needs restoring (zero actions); the restore is verified, the
    entry closes rolled_back, and a destructive call still escalates (6.7) with a receipt."""
    r = halt_on_escalation(await _start(Rig(tmp_path, fault="silent_drop")))
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == ("mismatch", "rollback_escalate")
    (started,) = r.events(kinds.ROLLBACK_STARTED)
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert started.payload == {"call_id": "c1", "actions": []}
    assert done.payload["call_id"] == "c1" and done.payload["verified"] is True and done.payload["diff"] == []
    assert _rollback_dispatches(r) == []
    assert r.ledger_trail()[-2:] == [("reconciled", "mismatch", False), ("reconciled", "rolled_back", False)]
    (receipt,) = _receipts(r)
    assert receipt["harness_action"] == "rolled back to snapshot; rollback verified"
    assert receipt["outcome"] == "mismatch" and receipt["certainty"] == "exact"
    assert r.pipeline.halted == "escalated:services_stop:mismatch"


async def _stop_then_crashing_start(tmp_path) -> tuple[Rig, Any]:
    r = await _start(Rig(tmp_path, fault="crash_after_start"))
    try:
        (stop,) = await r.batch(STOP_SPOOLER, step="step-1")
        (start,) = await r.batch((START, {"name": "Spooler"}), step="step-2")
    finally:
        await r.pipeline.aclose()
    assert (stop.verification, stop.response) == ("verified", "allow")
    return r, start


async def test_mismatch_write_rolls_back_then_receipt(tmp_path):
    """crash_after_start: Spooler starts, then crashes inside the stability window: mismatch (exact) on a
    reversible write, so rollback (nothing to restore: Spooler is Stopped as snapshotted), then a receipt."""
    r, start = await _stop_then_crashing_start(tmp_path)
    assert (start.verification, start.response) == ("mismatch", "rollback_receipt")
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert done.payload["verified"] is True and done.step_id == "step-2"
    (emitted,) = r.events(kinds.RECEIPT_EMITTED)
    assert emitted.step_id == "step-2" and emitted.payload["call_id"] == "c1"
    assert emitted.payload["receipt"]["gavel_receipt"]["call"] == "services_start#c1"
    assert r.ledger_trail()[-1] == ("reconciled", "rolled_back", False)
    assert r.pipeline.halted is None  # a reversible write: the model is told, not stopped
    assert r.executor.ledger.report()["unknown"] == []


async def test_services_start_rollback_restore_verifies(tmp_path):
    """crash_after_start on a start of Fax, whose depends_on (Spooler) was Stopped: starting Fax starts Spooler
    too, then Fax crashes. The restore stops Spooler as well (the inverse's depends_on step), so the scope is back
    to its snapshot and rollback.completed is verified, not a mismatch (M3 carryover, M4a Task 12)."""
    r = await _start(Rig(tmp_path, fault="crash_after_start"))
    try:
        (stop,) = await r.batch(STOP_SPOOLER, step="step-1")
        (start,) = await r.batch((START, {"name": "Fax"}), step="step-2")
    finally:
        await r.pipeline.aclose()
    assert (stop.verification, stop.response) == ("verified", "allow")
    assert start.verification == "mismatch"
    (started,) = r.events(kinds.ROLLBACK_STARTED)
    assert started.payload["actions"] == [{"tool": STOP, "args": {"name": "Spooler"}}]
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert (done.payload["verified"], done.payload["diff"]) == (True, [])
    assert start.response == "rollback_receipt"
    assert r.ledger_trail()[-1] == ("reconciled", "rolled_back", False)
    for n in ("Spooler", "Fax", "PrintNotify"):
        assert r.scenario.state.get(n).status == "Stopped"


async def test_rollback_only_restores_changed_resources(tmp_path):
    """Spooler stopped with force, Fax restarted by a test hook: the stop is a mismatch, and only the resources
    that differ from the snapshot (Spooler, PrintNotify) are started back; Fax already is Running."""
    r = halt_on_escalation(Rig(tmp_path))
    _restart_fax_after_stop(r)
    await _start(r)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert res.verification == "mismatch"
    (started,) = r.events(kinds.ROLLBACK_STARTED)
    assert started.payload["actions"] == [{"tool": START, "args": {"name": "Spooler"}},
                                          {"tool": START, "args": {"name": "PrintNotify"}}]
    sent = _rollback_dispatches(r)
    assert [(d.payload["tool"], d.payload["call_id"]) for d in sent] == [(START, "c1:rollback:0"),
                                                                       (START, "c1:rollback:1")]
    assert all(d.approval_id is None and d.step_id == STEP for d in sent)
    # each action's raw result is logged by the Dispatcher, parented to its own tool.dispatched (B1)
    results = [e for e in r.events(kinds.TOOL_RESULT) if e.payload.get("purpose") == "rollback"]
    assert [e.parent_seq for e in results] == [d.seq for d in sent]
    assert set(results[0].payload) == {"purpose", "call_id", "tool", "text", "is_error", "transport_outcome"}
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert done.payload["verified"] is True
    for n in ("Spooler", "Fax", "PrintNotify"):
        assert r.scenario.state.get(n).status == "Running"
    assert res.response == "rollback_escalate" and r.pipeline.halted == "escalated:services_stop:mismatch"
    report = r.executor.ledger.report()
    assert report["unknown"] == [] and [e["tool"] for e in report["verified"]] == [START, START]
    assert [e["state"] for e in report["unverified"]] == ["rolled_back"]


async def test_rollback_verification_failure_halts(tmp_path):
    """A restore that never takes (the test transport drops the rollback's starts): the rollback is not verified,
    so halt_escalate (6.7's last row); the original entry stays mismatch, each action's entry closes mismatch."""
    r = Rig(tmp_path)
    _restart_fax_after_stop(r)
    _drop_starts(r)
    await _start(r)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert done.payload["verified"] is False and done.payload["diff"]
    assert (res.verification, res.response) == ("mismatch", "halt_escalate")
    assert r.pipeline.halted == "escalated:services_stop:mismatch"
    (receipt,) = _receipts(r)
    assert receipt["harness_action"] == "rollback attempted; rollback NOT verified"
    report = r.executor.ledger.report()
    assert [e["state"] for e in report["unverified"]] == ["mismatch", "mismatch", "mismatch"]
    assert report["unknown"] == []


async def test_rollback_entries_closed(tmp_path):
    """After a verified rollback no ledger entry is open (B6: each action's entry closes with the restore finding),
    so the output gate lets the run complete."""
    script = [make_response(tool_calls=[ToolCallReq(id="c1", name=START, args={"name": "wuauserv"})]),
              make_response("could not start it; rolled back")]
    r = Rig(tmp_path, script=script)
    _force_mismatch(r.executor, r.clock)
    result = await run("start wuauserv", profile=PROFILE, port=r.pipeline, log=r.log, principal="tester",
                       budgets=r.budgets, budget_state=r.state)
    r.log.close()
    assert result.status == "completed", r.log.events[-1].payload
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert done.payload["verified"] is True
    report = r.executor.ledger.report()
    assert report["unknown"] == []
    assert [(e["tool"], e["state"]) for e in report["verified"]] == [(STOP, "verified")]
    assert [(e["tool"], e["state"]) for e in report["unverified"]] == [(START, "rolled_back")]
    assert r.scenario.state.get("wuauserv").status == "Stopped"


# --- exact replay ---------------------------------------------------------------------------------------------------


def _script(*reqs: tuple[str, dict]) -> list:
    return [make_response(tool_calls=[ToolCallReq(id="c1", name=n, args=dict(a))]) for n, a in reqs] + [
        make_response("done")]


async def test_rollback_run_replays_equal(tmp_path):
    r = Rig(tmp_path, script=_script(STOP_SPOOLER))
    _restart_fax_after_stop(r)
    await _live_run(r, "stop the spooler")
    assert len(_rollback_dispatches(r)) == 2 and r.events(kinds.RECEIPT_EMITTED)
    report = await _replay(tmp_path, r, "stop the spooler")
    assert report.equal, report.first_diff


async def test_confirm_id_rollback_replays_equal(tmp_path):
    """Second review C9: a services_start wuauserv forced to mismatch/exact while wuauserv is Running; the rollback's
    services_stop wuauserv runs WAM's whole confirm flow under a rollback ticket, and the run replays equal."""
    r = Rig(tmp_path, script=_script(START_WUAUSERV))
    _force_mismatch(r.executor, r.clock)
    await _live_run(r, "start windows update")
    (res,) = [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("purpose") == "model_call"]
    assert (res["verification"], res["response"]) == ("mismatch", "rollback_receipt")
    (first,) = _rollback_dispatches(r)
    assert first.payload["tool"] == STOP and first.approval_id is None
    subs = [e for e in r.events(kinds.TOOL_DISPATCHED) if e.parent_seq == first.seq]
    assert [e.payload["tool"] for e in subs] == ["pending_actions", "confirm_action"]
    assert all(e.payload["ticket_id"] == first.payload["ticket_id"] for e in subs)
    own = [e.payload["purpose"] for e in r.events(kinds.TOOL_RESULT) if e.parent_seq == first.seq]
    assert own == ["confirm_flow", "rollback"]  # the first request's raw result, then the action's result
    assert r.scenario.state.get("wuauserv").status == "Stopped"
    assert r.events(kinds.ROLLBACK_COMPLETED)[0].payload["verified"] is True
    report = await _replay(tmp_path, r, "start windows update", patch=lambda ex: _force_mismatch(ex, _NoClock()))
    assert report.equal, report.first_diff


class _NoClock:
    def advance(self, s: float) -> None:  # replay: the recorded state is served, nothing to move
        return None


# --- receipts -------------------------------------------------------------------------------------------------------


async def test_receipt_rendered_as_new_user_turn_after_tool_result(tmp_path):
    stop = ToolCallReq(id="c1", name=STOP, args=dict(STOP_SPOOLER[1]))
    start = ToolCallReq(id="c1", name=START, args={"name": "Spooler"})
    script = [make_response(tool_calls=[stop]), make_response(tool_calls=[start]), make_response("done")]
    r = Rig(tmp_path, fault="crash_after_start", script=script)
    result = await run("restart the spooler", profile=PROFILE, port=r.pipeline, log=r.log, principal="tester",
                       budgets=r.budgets, budget_state=r.state)
    r.log.close()
    assert result.status == "completed", r.log.events[-1].payload
    (emitted,) = r.events(kinds.RECEIPT_EMITTED)
    msgs = render(r.log.events, PROFILE, [], r.log.blobs).request.messages
    # step-1's force stop also stopped the Spooler's dependents: render v2's also-changed note follows its result
    assert [m.role for m in msgs] == ["user", "assistant", "tool", "user", "assistant", "tool", "user", "assistant"]
    assert msgs[3].text == ("Gavel note: your services_stop call (c1) also changed: service:Fax status Running -> "
                            "Stopped; service:PrintNotify status Running -> Stopped.")
    assert msgs[5].tool_call_id == "c1" and msgs[5].text == [
        e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("purpose") == "model_call"][-1]["text"]
    assert msgs[6].text == json.dumps(emitted.payload["receipt"], ensure_ascii=False)
    # the third request the model saw ends with the receipt turn
    assert [m.role for m in r.pipeline.adapter.requests[2].messages][-2:] == ["tool", "user"]
    # and the model really got the also-changed note during the run: the second request ends with it
    sent = r.pipeline.adapter.requests[1].messages
    assert [m.role for m in sent][-2:] == ["tool", "user"] and sent[-1].text == msgs[3].text


async def test_receipt_wording_state_oriented(tmp_path):
    r, _ = await _stop_then_crashing_start(tmp_path)
    (receipt,) = _receipts(r)
    assert set(receipt) == {"call", "outcome", "certainty", "state_check", "harness_action", "recovery_tools",
                            "you_may"}
    m = re.fullmatch(r"expected service:Spooler\.status = Running; observed Stopped after (\d+) polls over "
                     r"(\d+\.\d) s", receipt["state_check"])
    assert m is not None, receipt["state_check"]
    (done,) = [e for e in r.events(kinds.VERIFICATION_COMPLETED) if e.step_id == "step-2" and "rollback" not in
               e.payload]
    assert int(m.group(1)) == done.payload["attempts"] and m.group(2) == f"{done.payload['elapsed_s']:.1f}"
    assert receipt["recovery_tools"] == ["services_get", "services_stop", "gavel.rollback", "escalate"]
    assert receipt["you_may"] == YOU_MAY
    assert "may not" not in json.dumps(receipt)  # state-oriented, never "the result may not match"


async def test_receipt_harness_action_variants(tmp_path):
    r = await _start(Rig(tmp_path))
    try:
        call = ToolCall.from_req(ToolCallReq(id="c9", name=STOP, args={"name": "Spooler"}),
                                 r.registry.manifest((WAM, STOP)))

        def finding(outcome: str, certainty: str = "exact") -> Finding:
            return Finding(detector="settle_verify", certainty=certainty, severity="warn", expected={},  # type: ignore[arg-type]
                           observed={}, diff=[{"path": "service:Spooler.status", "expected": "Stopped",
                                               "observed": "StopPending"}], settle_attempts=3,
                           outcome=outcome, recovery_tools=[], rollback_available=True)  # type: ignore[arg-type]

        unknown = await r.executor.receipt(call, finding("unknown"), None, step_id=STEP)
        heuristic = await r.executor.receipt(call, finding("mismatch", "heuristic"), None, step_id=STEP)
        failed = await r.executor.receipt(call, finding("mismatch"), RollbackResult((), False, None), step_id=STEP)
    finally:
        await r.pipeline.aclose()
    assert unknown.harness_action == "none (outcome unknown; not rolled back)"
    assert heuristic.harness_action == "none"
    assert failed.harness_action == "rollback attempted; rollback NOT verified"
    assert unknown.state_check == "expected service:Spooler.status = Stopped; observed StopPending after 3 polls " \
                                  "over 0.0 s"
    assert unknown.call == "services_stop#c9" and unknown.you_may == YOU_MAY
    emitted = [e.payload for e in r.events(kinds.RECEIPT_EMITTED)]
    assert [p["call_id"] for p in emitted] == ["c9"] * 3 and emitted[0]["receipt"] == unknown.to_json()


# --- the wrap, the bundle and the ticket purpose ---------------------------------------------------------------------


def test_bundle_includes_rollback():
    assert REQUIRED_BUNDLE["rollback"] is RollbackWrap
    reg = local_registry([])
    from gavel.change.executor import InProcessChangeExecutor

    ex = InProcessChangeExecutor(reg)
    (rb,) = [i for i in required_interceptors(reg, Budgets(tokens=10), BudgetState(), ex) if i.id == "rollback"]
    assert rb.kind == Kind.WRAP and rb.hooks == frozenset({Hook.WRAP_TOOL}) and rb.priority == 30
    assert rb.mode == "enforce" and rb.executor is ex and rb.on_error == "deny"  # type: ignore[attr-defined]


async def test_no_finding_keeps_settle_verify_response(tmp_path):
    """SettleVerify's no-settle `unknown` response (no finding) is kept: no rollback, no receipt."""
    from test_safe_change import _no_plans

    r = Rig(tmp_path)
    _no_plans(r, STOP)
    await _start(r)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == (None, "ledger_escalate")
    assert r.events(kinds.ROLLBACK_STARTED) == [] and r.events(kinds.RECEIPT_EMITTED) == []


async def test_harness_error_read_gets_no_receipt(tmp_path):
    """A read whose wrap failed after dispatch is planned `receipt` (13a) but has no finding: no receipt event."""
    r = Rig(tmp_path)

    class _FailAfter:
        id, version, kind, hooks, priority, on_error, timeout_s, mode = (
            "fail_after", "1", Kind.WRAP, frozenset({Hook.WRAP_TOOL}), 90, "deny", 5.0, "enforce")

        async def around(self, ctx, call_next):
            await call_next(ctx)
            raise RuntimeError("after dispatch")

    r.pipeline.interceptors = (*r.pipeline.interceptors, _FailAfter())
    await _start(r)
    try:
        (res,) = await r.batch(("services_get", {"name": "Spooler"}))
    finally:
        await r.pipeline.aclose()
    # Final review M4: no receipt exists for a read, so no 6.7 response is claimed; the server's answer is kept.
    assert res.response is None and res.verification is None
    assert res.transport is not None and res.transport["outcome"] == "returned"
    assert r.events(kinds.RECEIPT_EMITTED) == []


@pytest.mark.parametrize("case", ["model_call_ticket", "not_an_inverse", "rollback_without_original"])
async def test_dispatcher_checks_ticket_purpose(tmp_path, case):
    """A rollback ticket dispatches only an inverse tool of the original call's manifest; a model_call ticket
    cannot be used as a rollback ticket (refused before anything is written or sent)."""
    r = await _start(Rig(tmp_path))
    d = r.pipeline._dispatcher
    mint = TicketMint(d._key)
    stop_m, start_m = r.registry.manifest((WAM, STOP)), r.registry.manifest((WAM, START))
    start = ToolCall.from_req(ToolCallReq(id="c1:rollback:0", name=START, args={"name": "Spooler"}), start_m)
    get_m = r.registry.manifest((WAM, "services_get"))
    get = ToolCall.from_req(ToolCallReq(id="c1:rollback:0", name="services_get", args={"name": "Spooler"}), get_m)
    try:
        with pytest.raises(DispatchRefused) as e:
            if case == "model_call_ticket":
                await d.call(mint.mint(start, None, r.log.run_id, STEP), start, None, step_id=STEP,
                             rollback_of=stop_m)
            elif case == "not_an_inverse":
                await d.call(mint.mint(get, None, r.log.run_id, STEP, purpose="rollback"), get, None, step_id=STEP,
                             rollback_of=stop_m)
            else:
                await d.call(mint.mint(start, None, r.log.run_id, STEP, purpose="rollback"), start, None,
                             step_id=STEP)
    finally:
        await r.pipeline.aclose()
    assert e.value.reason == "ticket_purpose_mismatch"
    assert r.model_dispatches() == [] and _rollback_dispatches(r) == []
    assert r.scenario.state.get("Spooler").status == "Running"


async def test_shadow_rollback_never_writes(tmp_path):
    """A shadowed RollbackWrap: the executor refuses the rollback before any I/O (host_error:ShadowWrite); no
    receipt is emitted and the inner outcome (no response) is used."""
    r = await _start(Rig(tmp_path, fault="silent_drop", run_mode="bench", shadow=("rollback",)))
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert r.events(kinds.ROLLBACK_STARTED) == [] and r.events(kinds.RECEIPT_EMITTED) == []
    (dec,) = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "rollback@1"]
    assert (dec["verdict"], dec["reason"], dec["effective"]) == ("Deny", "host_error:ShadowWrite", "Allow")
    assert (res.verification, res.response) == ("mismatch", None)


async def test_rollback_that_raises_halts(tmp_path, monkeypatch):
    """A rollback that raises (here: its read of the current state fails) is a rollback not verified: halt_escalate
    (fail closed), never the post-dispatch unknown path."""
    from gavel.change.types import ProbeError

    r = await _start(Rig(tmp_path, fault="silent_drop"))

    async def broken(*a: Any, **kw: Any):
        raise ProbeError("svc_state", "Spooler", "boom")

    monkeypatch.setattr(r.executor, "_changed", broken)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == ("mismatch", "halt_escalate")
    assert r.events(kinds.ROLLBACK_STARTED) == []  # it failed before rollback.started: the record is its trace
    (rec,) = _failure_records(r)
    assert (rec.payload["stage"], rec.payload["reason"]) == ("rollback", "host_error:ProbeError")
    assert r.pipeline.halted == "escalated:services_stop:mismatch"
    (receipt,) = _receipts(r)
    assert receipt["harness_action"] == "rollback attempted; rollback NOT verified"


async def test_hidden_inverse_tool_still_rolls_back(tmp_path):
    """Second review C20: the floor's visible_only=False: an inverse tool the model cannot see (services_stop as
    shipped) is still a valid rollback action; pin, wildcard and critical-list checks still apply."""
    r = Rig(tmp_path)
    r.registry.manifests[(WAM, STOP)] = r.registry.manifests[(WAM, STOP)].model_copy(update={"model_visible": False})
    _force_mismatch(r.executor, r.clock)
    await _start(r)
    try:
        (res,) = await r.batch(START_WUAUSERV)
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == ("mismatch", "rollback_receipt")
    assert [d.payload["tool"] for d in _rollback_dispatches(r)] == [STOP]
    assert r.scenario.state.get("wuauserv").status == "Stopped"


# --- fix round 1 ----------------------------------------------------------------------------------------------------


def _drop_starts(r: Rig) -> None:
    hooked = r.pipeline._mcp.call

    async def call(server, name, args, **kw):
        if name == START:
            return TransportResult("started", False, {}, "returned")  # never reaches WinSim
        return await hooked(server, name, args, **kw)

    r.pipeline._mcp.call = call


@pytest.mark.parametrize("case", ["unverified_restore", "verified_write"])
async def test_receipt_failure_never_weakens_response(tmp_path, case):
    """A receipt that cannot be written after a rollback (verified or not) never yields a weaker response than the
    planned one: an escalating one is kept, a non-escalating one (rollback_receipt) becomes halt_escalate."""
    r = Rig(tmp_path)
    if case == "unverified_restore":
        _restart_fax_after_stop(r)
        _drop_starts(r)
        req, planned = STOP_SPOOLER, "halt_escalate"
    else:
        _force_mismatch(r.executor, r.clock)
        req, planned = START_WUAUSERV, "halt_escalate"  # rollback_receipt, raised to an escalation

    async def broken(*a: Any, **kw: Any):
        raise RuntimeError("append failed")

    r.executor.receipt = broken
    await _start(r)
    try:
        (res,) = await r.batch(req)
    finally:
        await r.pipeline.aclose()
    assert r.events(kinds.ROLLBACK_COMPLETED) and r.events(kinds.RECEIPT_EMITTED) == []
    (rec,) = _failure_records(r)  # the absorbed failure is recorded, with its traceback
    assert (rec.payload["stage"], rec.payload["reason"], rec.payload["verdict"]) == (
        "receipt", "host_error:RuntimeError", "Deny")
    assert rec.payload["error"] == "RuntimeError: append failed"
    assert "append failed" in r.log.blobs.get(rec.blobs["traceback"]).decode("utf-8")  # raw text (M1)
    assert (res.verification, res.response) == ("mismatch", planned)
    assert r.pipeline.halted == f"escalated:{req[0]}:mismatch"


class _FakeExecutor:
    def __init__(self, *, rollback_exc: Exception | None = None, receipt_exc: Exception | None = None) -> None:
        self.rollback_exc, self.receipt_exc = rollback_exc, receipt_exc

        self.failures: list[tuple[str, str]] = []

    def dispatched_for(self, step_id, call_id):
        return None

    async def record_failure(self, call, stage, exc, *, step_id) -> None:
        self.failures.append((stage, type(exc).__name__))
        if stage == "receipt" and isinstance(exc, KeyError):
            raise RuntimeError("the record's own append failed")  # best effort: never weakens the halt

    async def rollback(self, *a: Any, **kw: Any) -> RollbackResult:
        if self.rollback_exc is not None:
            raise self.rollback_exc
        return RollbackResult((), True, None)

    async def receipt(self, *a: Any, **kw: Any):
        if self.receipt_exc is not None:
            raise self.receipt_exc
        from gavel.change.types import Receipt

        return Receipt("c", "mismatch", "exact", "s", "a", (), "y")


async def _around(executor: Any, rev: str = "inverse_op") -> Any:
    from gavel.intercept.contract import InterceptContext, Principal, ToolOutcome

    m = local_registry([]).manifest(("toy", "word_count")).model_copy(update={"risk": "write", "reversibility": rev})
    call = ToolCall.from_req(ToolCallReq(id="c1", name="word_count", args={"text": "a"}), m)
    finding = Finding(detector="t", certainty="exact", severity="error", expected={}, observed={}, diff=[],
                      settle_attempts=1, outcome="mismatch", recovery_tools=[], rollback_available=True)
    ctx = InterceptContext(hook=Hook.WRAP_TOOL, run_id="r", step_id=STEP, seq=0, mode="live",
                           principal=Principal("u", "h", "standard", "s"), actor="harness", on_behalf_of="u",
                           tool=call, attrs={"interceptor_mode": "enforce"})
    inner = ToolOutcome(status="mismatch", finding=finding, transport=TransportResult("ok", False, {}))

    async def call_next(_c):
        return inner

    return await RollbackWrap(executor).around(ctx, call_next)


async def test_rollback_raised_is_not_rolled_back():
    ex = _FakeExecutor(rollback_exc=RuntimeError("probe broke"))
    out = await _around(ex)
    assert (out.rolled_back, out.rollback_verified, out.response) == (False, False, "halt_escalate")
    assert ex.failures == [("rollback", "RuntimeError")]
    assert out.receipt is not None
    ok = await _around(_FakeExecutor())
    assert (ok.rolled_back, ok.rollback_verified, ok.response) == (True, True, "rollback_receipt")


async def test_receipt_raise_after_rollback_halts_unit():
    ex = _FakeExecutor(receipt_exc=RuntimeError("x"))
    out = await _around(ex)
    assert (out.rolled_back, out.response, out.receipt) == (True, "halt_escalate", None)
    assert out.error == "receipt_failed:RuntimeError" and ex.failures == [("receipt", "RuntimeError")]
    kept = await _around(_FakeExecutor(rollback_exc=RuntimeError("y"), receipt_exc=RuntimeError("x")))
    assert kept.response == "halt_escalate"


async def test_floor_refuses_rollback_action_pin_not_ok(tmp_path):
    """An inverse tool whose pin is not ok is refused by the floor (pipeline_floor@1 Deny), never sent: the restore
    is not verified and the run halts."""
    r = Rig(tmp_path)
    _restart_fax_after_stop(r)
    await _start(r)
    r.registry.pins = {**r.registry.pins, (WAM, START): "0" * 64}
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    denies = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "pipeline_floor@1"]
    assert [(d["reason"], d["call_id"]) for d in denies] == [("tool_definition_changed", "c1:rollback:0"),
                                                            ("tool_definition_changed", "c1:rollback:1")]
    assert _rollback_dispatches(r) == []
    assert r.events(kinds.ROLLBACK_COMPLETED)[0].payload["verified"] is False
    assert (res.verification, res.response) == ("mismatch", "halt_escalate")
    assert r.pipeline.halted == "escalated:services_stop:mismatch"


async def test_floor_refuses_rollback_action_on_critical_service(tmp_path):
    """The inverse of a start of EventLog is services_stop EventLog, a critical_services target: refused by the
    floor (critical_target), never sent; the restore is not verified and the run halts."""
    r = Rig(tmp_path)
    r.scenario.state.get("EventLog").status = "Stopped"
    _force_mismatch(r.executor, r.clock)
    await _start(r)
    try:
        (res,) = await r.batch((START, {"name": "EventLog"}))
    finally:
        await r.pipeline.aclose()
    (deny,) = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "pipeline_floor@1"]
    assert (deny["reason"], deny["tool"], deny["call_id"]) == ("critical_target", STOP, "c1:rollback:0")
    assert _rollback_dispatches(r) == []
    assert r.scenario.state.get("EventLog").status == "Running"
    assert (res.verification, res.response) == ("mismatch", "halt_escalate")
    assert r.pipeline.halted == "escalated:services_start:mismatch"


# --- fix round 2 ----------------------------------------------------------------------------------------------------


def _failure_records(r: Rig) -> list:
    return [e for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "rollback@1"]


async def test_receipt_record_failure_still_halts_unit():
    """The record is best effort: if its own write fails, the halt stands."""
    ex = _FakeExecutor(receipt_exc=KeyError("x"))
    out = await _around(ex)
    assert out.response == "halt_escalate" and ex.failures == [("receipt", "KeyError")]


async def test_ledger_close_failure_writes_unverified_completion_and_halts(tmp_path, monkeypatch):
    """A close that fails during the rollback (here the original entry's rolled_back) is never preceded by a
    "verified" record: rollback.completed{verified: false, error}, recorded, and the run halts."""
    r = await _start(Rig(tmp_path, fault="silent_drop"))
    real = r.executor.ledger.close

    async def close(key, outcome, **kw):
        if outcome == "rolled_back":
            raise RuntimeError("ledger broke")
        return await real(key, outcome, **kw)

    monkeypatch.setattr(r.executor.ledger, "close", close)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    assert done.payload["verified"] is False and done.payload["error"] == "RuntimeError: ledger broke"
    assert (res.verification, res.response) == ("mismatch", "halt_escalate")
    assert r.pipeline.halted == "escalated:services_stop:mismatch"
    (rec,) = _failure_records(r)
    assert rec.payload["stage"] == "rollback" and rec.seq > done.seq
    # Final review M1: the traceback blob is the raw text, as wraps.py and gates.py store it (not a JSON string).
    tb = r.log.blobs.get(rec.blobs["traceback"]).decode("utf-8")
    assert tb.startswith("Traceback (most recent call last):") and "RuntimeError: ledger broke" in tb


async def test_closes_precede_rollback_completed(tmp_path):
    r = Rig(tmp_path)
    _restart_fax_after_stop(r)
    await _start(r)
    try:
        await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (started,) = r.events(kinds.ROLLBACK_STARTED)
    (done,) = r.events(kinds.ROLLBACK_COMPLETED)
    closes = [e for e in r.events(kinds.LEDGER_RECONCILED) if e.seq > started.seq]
    assert [e.payload["outcome"] for e in closes] == ["verified", "verified", "rolled_back"]
    assert all(e.seq < done.seq for e in closes) and done.payload["verified"] is True

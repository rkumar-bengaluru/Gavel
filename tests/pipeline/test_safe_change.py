"""SnapshotWrap, SettleVerifyWrap and the design 6.7 response policy (Task 13a; design 4.7, 6.5, 6.7, 6.9).

In-process WinSim on a ManualClock shared with the executor (call_timeout_s=0.5: the only real waits), with
services_start/services_stop made model-visible in the test registry and a ScriptedApprovalPort.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.response import ESCALATING, after_rollback, plan_response, response_for
from gavel.change.types import ProbeError, TemplateError
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.builtin.settle_verify import SettleVerifyWrap
from gavel.intercept.builtin.snapshot import SnapshotWrap
from gavel.intercept.bundle import REQUIRED_BUNDLE, BundleMissing, check_bundle, required_interceptors
from gavel.intercept.contract import Finding, Hook, Kind, Principal, ToolCall
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import ToolManifest, load_manifests
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
STOP = "services_stop"
START = "services_start"
STEP = "step-1"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
APPROVE = ApprovalDecision("approve", "human:p")
HALT = ApprovalDecision("reject", "human:p")  # [h]alt on a post-execution escalation card (Task 14)
PROFILE = load_profile("test-frontier")
SAFE_CHANGE = ("snapshot@1", "settle_verify@1")


class Rig:
    """A Pipeline (required bundle, the executor on the shared ManualClock) over an in-process WinSim."""

    def __init__(self, tmp_path, *, fault: str | None = None, run_mode: str = "live", shadow: tuple = (),
                 script=None, elevated: Any = True) -> None:
        self.clock = ManualClock()
        self.scenario = load_scenario(WINSIM_SCENARIO, clock=self.clock, seed=7)
        self.scenario.elevated = elevated  # D25: what WinSim's sim_probe_host_info reports (None: not served)
        server = build_server(self.scenario, fault=FaultSpec(fault) if fault else None)
        self.spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                               call_timeout_s=0.5, inproc=server)
        self.registry = local_registry([self.spec])
        for t in (STOP, START):
            self.registry.manifests[(WAM, t)] = self.registry.manifests[(WAM, t)].model_copy(
                update={"model_visible": True})
        self.log = EventLog.create(tmp_path / "run")
        self.budgets, self.state = Budgets(tokens=10**9), BudgetState()
        self.executor = InProcessChangeExecutor(self.registry, clock=self.clock)
        self.approvals = ScriptedApprovalPort([APPROVE] * 10)
        self.items = required_interceptors(self.registry, self.budgets, self.state, self.executor)
        for i in self.items:
            if i.id in shadow:
                i.mode = "shadow"
        self.pipeline = Pipeline(
            self.items, self.log, PRINCIPAL, self.approvals, run_mode, registry=self.registry, servers=[self.spec],
            executor=self.executor, adapter=FakeAdapter(PROFILE, script or []),
        )

    async def start(self) -> None:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": {}}}})
        await self.pipeline.agent_startup()

    async def batch(self, *reqs: tuple[str, dict], step: str = STEP) -> list:
        calls = [ToolCallReq(id=f"c{n + 1}", name=name, args=dict(args)) for n, (name, args) in enumerate(reqs)]
        return await self.pipeline.tool_batch(calls, step_id=step)

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def model_dispatches(self) -> list:
        return [e for e in self.events(kinds.TOOL_DISPATCHED) if e.payload["purpose"] == "model_call"]

    def wrap_decisions(self) -> list[dict]:
        return [e.payload for e in self.events(kinds.DECISION_MADE) if e.payload["interceptor"] in SAFE_CHANGE]

    def ledger_trail(self) -> list[tuple]:
        out: list[tuple] = []
        for e in self.log.events:
            if e.kind == kinds.LEDGER_ADVANCED:
                out.append(("advanced", e.payload["from"], e.payload["to"]))
            elif e.kind == kinds.LEDGER_RECONCILED:
                out.append(("reconciled", e.payload["outcome"], e.payload["late"]))
        return out


class KindPort(ScriptedApprovalPort):
    """Approves every pre-execution card and answers every post-execution card with `post` ([h]alt by default)."""

    def __init__(self, post: ApprovalDecision = HALT) -> None:
        super().__init__([])
        self.post = post

    async def request(self, card):
        self.cards.append(card)
        return APPROVE if card.kind == "pre_execution" else self.post


def halt_on_escalation(r: Rig) -> Rig:
    r.approvals = r.pipeline.approval_port = KindPort()
    return r


async def _rig(tmp_path, **kw) -> Rig:
    r = Rig(tmp_path, **kw)
    await r.start()
    return r


STOP_SPOOLER = (STOP, {"name": "Spooler", "force": True})


# --- the wraps ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["enforce", "shadow"])
async def test_read_tools_skip_safe_change_wraps(tmp_path, mode):
    shadow = ("snapshot", "settle_verify") if mode == "shadow" else ()
    r = await _rig(tmp_path, run_mode="bench" if shadow else "live", shadow=shadow)
    try:
        (res,) = await r.batch(("services_get", {"name": "Spooler"}))
    finally:
        await r.pipeline.aclose()
    assert res.origin == "dispatched" and not res.is_error
    assert res.verification is None and res.response is None
    for kind in (kinds.SNAPSHOT_TAKEN, kinds.SETTLE_POLLED, kinds.VERIFICATION_COMPLETED, kinds.LEDGER_OPENED):
        assert r.events(kind) == []
    assert r.wrap_decisions() == []  # passed straight through, logged nothing (in shadow too)


async def test_stop_verified_clean(tmp_path):
    r = await _rig(tmp_path)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert res.origin == "dispatched" and not res.is_error
    assert (res.verification, res.response) == ("verified", "allow")
    (snap,) = r.events(kinds.SNAPSHOT_TAKEN)
    assert snap.payload["call_id"] == "c1" and snap.payload["reversible"] is True
    polls = r.events(kinds.SETTLE_POLLED)
    (done,) = r.events(kinds.VERIFICATION_COMPLETED)
    assert polls and snap.seq < r.model_dispatches()[0].seq < polls[0].seq < done.seq
    assert (done.payload["outcome"], done.payload["certainty"]) == ("verified", "exact")
    assert r.events(kinds.RECEIPT_EMITTED) == [] and r.events(kinds.ROLLBACK_STARTED) == []
    assert r.ledger_trail()[-1] == ("reconciled", "verified", False)
    assert r.wrap_decisions() == []  # the wraps annotate: nothing replaced, nothing logged
    assert r.pipeline.halted is None
    assert r.scenario.state.get("Spooler").status == "Stopped"


async def test_stop_already_stopped_verified_no_rollback(tmp_path):
    r = await _rig(tmp_path)
    assert r.scenario.state.get("wuauserv").status == "Stopped"
    try:
        (res,) = await r.batch((STOP, {"name": "wuauserv"}))
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == ("verified", "allow")
    (done,) = r.events(kinds.VERIFICATION_COMPLETED)
    assert done.payload["outcome"] == "verified"
    assert r.events(kinds.ROLLBACK_STARTED) == [] and r.events(kinds.RECEIPT_EMITTED) == []
    assert r.pipeline.halted is None


async def test_stop_then_start_same_turn_not_refused(tmp_path):
    """Carry (b): the stop is verified and its entry closed inside its own wrap chain, before the start
    dispatches, so the executor's same-step backstop does not refuse the start."""
    r = await _rig(tmp_path)
    try:
        stop, start = await r.batch(STOP_SPOOLER, (START, {"name": "Spooler"}))
    finally:
        await r.pipeline.aclose()
    assert [e.payload["tool"] for e in r.model_dispatches()] == [STOP, START]
    assert (stop.verification, stop.response) == ("verified", "allow")
    assert (start.verification, start.response) == ("verified", "allow")
    assert [p["reason"] for p in (e.payload for e in r.events(kinds.DECISION_MADE))
            if p["interceptor"] == "ledger@1" and p["verdict"] == "Deny"] == []
    assert [t for t in r.ledger_trail() if t[0] == "reconciled"] == [("reconciled", "verified", False)] * 2
    assert r.scenario.state.get("Spooler").status == "Running"


@pytest.mark.parametrize("failure", ["probe_error", "template_error", "settle_mid_poll"])
async def test_verify_exception_ends_unknown(tmp_path, monkeypatch, failure):
    """Carry (a): any exception out of verify ends the call unknown through the post-dispatch WrapFailed path:
    the entry is abandoned to unknown (never verified), the response is ledger_escalate (destructive) and the
    run halts for the human."""
    r = await _rig(tmp_path)
    halt_on_escalation(r)

    if failure == "settle_mid_poll":
        async def broken_sleep(s: float) -> None:
            raise RuntimeError("clock broke mid-poll")

        monkeypatch.setattr(r.clock, "sleep", broken_sleep)  # Spooler is StopPending at the first poll
    else:
        exc = ProbeError("svc_state", "Spooler", "boom") if failure == "probe_error" else TemplateError("bad")

        async def verify(*a: Any, **kw: Any):
            raise exc

        monkeypatch.setattr(r.executor, "verify", verify)
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (dispatched,) = r.model_dispatches()
    assert res.origin == "harness" and res.is_error and res.dispatched_seq == dispatched.seq
    assert res.text.endswith("(the call was dispatched; its outcome is unknown)")
    assert (res.verification, res.response) == ("unknown", "ledger_escalate")
    trail = r.ledger_trail()
    assert trail[-1] == ("advanced", "dispatched", "unknown")
    assert not any(t[0] == "reconciled" for t in trail)
    (entry,) = r.executor.ledger.report()["unknown"]
    assert entry["state"] == "unknown"
    (deny,) = [p for p in r.wrap_decisions() if p["verdict"] == "Deny"]
    assert deny["interceptor"] == "settle_verify@1" and deny["reason"].startswith("host_error:")
    if failure == "settle_mid_poll":
        assert r.events(kinds.SETTLE_POLLED) and r.events(kinds.VERIFICATION_COMPLETED) == []
    assert r.pipeline.halted == "escalated:services_stop:unknown"


async def test_expired_confirmation_not_executed(tmp_path):
    """WAM's confirmation expired twice (nothing executed): not_executed with no finding, so no response (and no
    settle, rollback or receipt)."""
    r = await _rig(tmp_path)
    real = r.pipeline._mcp.call

    async def call(server, name, args, **kw):
        if name == "confirm_action":
            r.clock.advance(301)  # the confirmation outlived WAM's TTL
        return await real(server, name, args, **kw)

    r.pipeline._mcp.call = call
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert r.ledger_trail()[-1] == ("advanced", "dispatched", "expired")
    # not_executed annotates the innermost result: the model sees WAM's own answer, under its own origin
    assert res.is_error and res.origin == "dispatched" and "not found or expired" in res.text
    assert (res.verification, res.response) == (None, None)
    assert r.events(kinds.SETTLE_POLLED) == [] and r.events(kinds.VERIFICATION_COMPLETED) == []
    assert r.pipeline.halted is None


async def test_mismatch_escalates_and_cancels_later_siblings(tmp_path):
    """silent_drop: the stop is reported done but Spooler keeps running: mismatch (exact), destructive and
    reversible, so rollback_escalate (rolled back, Task 13b); the run halts and a later sibling is cancelled."""
    r = halt_on_escalation(await _rig(tmp_path, fault="silent_drop"))
    try:
        stop, get = await r.batch(STOP_SPOOLER, ("services_get", {"name": "W32Time"}))
    finally:
        await r.pipeline.aclose()
    assert (stop.verification, stop.response) == ("mismatch", "rollback_escalate")
    assert get.text == "cancelled: run halted"
    assert r.pipeline.halted == "escalated:services_stop:mismatch"
    assert [c.kind for c in r.approvals.cards] == ["pre_execution", "post_execution"]


# --- the response policy (design 6.7) ---------------------------------------------------------------------------

COLUMNS = {  # column -> (risk, reversibility)
    "read": ("read", None),
    "write_reversible": ("write", "inverse_op"),
    "destructive_reversible": ("destructive", "inverse_op"),
    "irreversible": ("destructive", "irreversible"),
}
TABLE = {
    ("verified", "exact"): ("allow", "allow", "allow", "allow"),
    ("mismatch", "exact"): ("receipt", "rollback_receipt", "rollback_escalate", "escalate"),
    ("mismatch", "heuristic"): ("receipt", "receipt_escalate", "escalate", "escalate"),
    ("unknown", "exact"): ("receipt", "ledger_receipt", "ledger_escalate", "ledger_escalate"),
}
CELLS = [(o, c, col, TABLE[(o, c)][k]) for (o, c) in TABLE for k, col in enumerate(COLUMNS)]


@pytest.mark.parametrize(("outcome", "certainty", "column", "expected"), CELLS)
def test_response_table(outcome, certainty, column, expected):
    risk, rev = COLUMNS[column]
    assert plan_response(risk, rev, outcome, certainty) == expected
    if column == "irreversible":  # every non-reversible reversibility, and a write, is the same column
        for risk2, rev2 in itertools.product(("write", "destructive"), (None, "irreversible", "compensate")):
            assert plan_response(risk2, rev2, outcome, certainty) == expected
    if column in ("write_reversible", "destructive_reversible"):  # inverse_op and, from M4b-1, snapshot_restore (D13)
        assert plan_response(risk, "inverse_op", outcome, certainty) == expected
        assert plan_response(risk, "snapshot_restore", outcome, certainty) == expected


@pytest.mark.parametrize("rev", ["compensate", None, "irreversible"])
def test_non_inverse_reversibility_uses_irreversible_column(rev):
    assert plan_response("destructive", rev, "mismatch", "exact") == "escalate"
    assert plan_response("write", rev, "mismatch", "exact") == "escalate"


def test_inverse_op_is_reversible():
    assert plan_response("destructive", "inverse_op", "mismatch", "exact") == "rollback_escalate"
    assert plan_response("write", "inverse_op", "mismatch", "exact") == "rollback_receipt"


@pytest.mark.parametrize(("column", "expected"), [("write_reversible", "halt_escalate"),
                                                  ("destructive_reversible", "halt_escalate")])
def test_response_table_rollback_failed_row(column, expected):
    risk, rev = COLUMNS[column]
    planned = plan_response(risk, rev, "mismatch", "exact")
    assert after_rollback(planned, False) == expected and expected in ESCALATING
    assert after_rollback(planned, True) == planned  # a verified rollback keeps the planned response
    for other in ("allow", "receipt", "escalate", "ledger_escalate"):
        assert after_rollback(other, False) == other  # no rollback ran: n/a


def test_response_escalating_set():
    assert ESCALATING == {"rollback_escalate", "receipt_escalate", "escalate", "ledger_escalate", "halt_escalate"}
    with pytest.raises(ValueError):
        plan_response("write", "inverse_op", "maybe", "exact")
    with pytest.raises(ValueError):
        plan_response("write", "inverse_op", "mismatch", "guess")


def _finding(outcome: str, certainty: str, rollback_available: bool) -> Finding:
    return Finding(detector="settle_verify", certainty=certainty, severity="error", expected={}, observed={},  # type: ignore[arg-type]
                   diff=[], settle_attempts=1, outcome=outcome, recovery_tools=[],  # type: ignore[arg-type]
                   rollback_available=rollback_available)


@pytest.mark.parametrize("risk", ["write", "destructive"])
def test_rollback_without_reversible_snapshot_escalates(risk):
    assert response_for(risk, "inverse_op", _finding("mismatch", "exact", False)) == "escalate"
    assert response_for(risk, "inverse_op", _finding("mismatch", "exact", True)).startswith("rollback_")
    assert response_for(risk, "inverse_op", _finding("unknown", "exact", False)) == plan_response(
        risk, "inverse_op", "unknown", "exact")


_ON_MISMATCH = {"rollback_then_receipt": "rollback_receipt", "rollback_then_escalate": "rollback_escalate",
                "receipt": "receipt", "escalate": "escalate"}


def test_on_outcome_matches_table():
    manifests = [m for m in load_manifests(MANIFEST_ROOT).values() if m.on_outcome is not None]
    assert {m.tool for m in manifests} >= {STOP, START}
    for m in manifests:
        oc = m.on_outcome
        assert plan_response(m.risk, m.reversibility, "verified", "exact") == "allow" == oc.verified
        assert plan_response(m.risk, m.reversibility, "mismatch", "exact") == _ON_MISMATCH[oc.mismatch], m.tool
        assert plan_response(m.risk, m.reversibility, "unknown", "exact") == oc.unknown, m.tool  # exact (M2)


# --- the result, the bundle and shadow ---------------------------------------------------------------------------


async def test_verification_field_on_tool_result(tmp_path):
    stop = ToolCallReq(id="c1", name=STOP, args={"name": "Spooler", "force": True})
    get = ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})
    r = Rig(tmp_path, script=[make_response(tool_calls=[stop]), make_response(tool_calls=[get]),
                              make_response("done")])
    try:
        result = await run("stop the spooler", profile=PROFILE, port=r.pipeline, log=r.log, principal="tester",
                           budgets=r.budgets, budget_state=r.state)
    finally:
        r.log.close()
    assert result.status == "completed"
    by_call = {e.payload["call_id"]: e.payload for e in r.events(kinds.TOOL_RESULT)
               if e.payload.get("purpose") == "model_call"}
    assert (by_call["c1"]["verification"], by_call["c1"]["response"]) == ("verified", "allow")
    assert "verification" not in by_call["c2"] and "response" not in by_call["c2"]  # a read has no finding


def test_required_bundle_includes_safe_change_wraps(tmp_path):
    assert REQUIRED_BUNDLE["snapshot"] is SnapshotWrap and REQUIRED_BUNDLE["settle_verify"] is SettleVerifyWrap
    reg = local_registry([])
    ex = InProcessChangeExecutor(reg)
    items = required_interceptors(reg, Budgets(tokens=10), BudgetState(), ex)
    wraps = {i.id: i for i in items if i.kind == Kind.WRAP}
    assert set(wraps) == {"snapshot", "rollback", "settle_verify"}
    for i, prio in ((wraps["snapshot"], 20), (wraps["settle_verify"], 40)):
        assert i.hooks == frozenset({Hook.WRAP_TOOL}) and i.priority == prio and i.on_error == "deny"
        assert i.version == "1" and i.mode == "enforce" and i.executor is ex  # type: ignore[attr-defined]
    check_bundle(items, "live")
    with pytest.raises(BundleMissing) as e:
        check_bundle([i for i in items if i.id != "settle_verify"], "live")
    assert e.value.missing == ["settle_verify"]
    wraps["snapshot"].mode = "shadow"
    with pytest.raises(BundleMissing):
        check_bundle(items, "live")
    check_bundle(items, "bench")


async def test_shadow_wraps_in_bench_never_write(tmp_path):
    """A shadow SnapshotWrap is refused by the executor before any I/O (host_error:ShadowWrite) and the call
    dispatches once; a shadow SettleVerifyWrap observes but never closes the entry, so the result has no finding
    and the entry stays open (fail closed)."""
    r = await _rig(tmp_path, run_mode="bench", shadow=("snapshot", "settle_verify"))
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert len(r.model_dispatches()) == 1 and res.origin == "dispatched"
    assert r.events(kinds.SNAPSHOT_TAKEN) == []
    snap_dec = [p for p in r.wrap_decisions() if p["interceptor"] == "snapshot@1"]
    assert [(p["verdict"], p["reason"], p["mode"], p["effective"]) for p in snap_dec] == [
        ("Deny", "host_error:ShadowWrite", "shadow", "Allow")]
    (done,) = r.events(kinds.VERIFICATION_COMPLETED)  # observed without a snapshot: expected effects only
    assert done.payload["outcome"] == "verified"
    assert (res.verification, res.response) == (None, None)
    assert not any(t[0] == "reconciled" for t in r.ledger_trail())
    (entry,) = r.executor.ledger.report()["unknown"]  # open: listed as unknown in the final report
    assert entry["state"] == "dispatched"
    assert r.pipeline.halted is None


# --- fix round 1 -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["settle", "verifier"])
def test_verified_mutating_manifest_needs_snapshot(field):
    from pydantic import ValidationError

    shipped = load_manifests(MANIFEST_ROOT)[(WAM, STOP)].model_dump()
    shipped["snapshot"] = None
    if field == "settle":
        shipped["verifier"] = None
    else:
        shipped["settle"] = None
    with pytest.raises(ValidationError, match="must declare snapshot"):
        ToolManifest.model_validate(shipped)
    shipped["settle"] = shipped["verifier"] = None  # neither: allowed (the both-absent pass-through)
    ToolManifest.model_validate(shipped)
    shipped["risk"] = "read"
    shipped["on_outcome"] = None  # a destructive tool's on_outcome is not a read's (final review M2)
    shipped.update(settle=load_manifests(MANIFEST_ROOT)[(WAM, STOP)].settle.model_dump())
    ToolManifest.model_validate(shipped)  # a read is never snapshotted


def _no_plans(r: Rig, tool: str, **update: Any) -> None:
    m = r.registry.manifests[(WAM, tool)]
    # No preview either: a call approved against a preview but without a snapshot to re-check it is refused
    # target_set_changed (SnapshotWrap), which these tests are not about.
    r.registry.manifests[(WAM, tool)] = m.model_copy(update={"snapshot": None, "settle": None, "verifier": None,
                                                             "preview": None, **update})


@pytest.mark.parametrize(("tool", "rev", "response", "halted"), [
    (STOP, "inverse_op", "ledger_escalate", "escalated:services_stop:unknown"),
    (START, "inverse_op", "ledger_receipt", None),
    (START, "irreversible", "ledger_escalate", "escalated:services_start:unknown"),
])
async def test_no_settle_spec_plans_unknown(tmp_path, tool, rev, response, halted):
    """No settle spec: no finding and the entry stays open, but in enforce 6.7 applies as for unknown."""
    r = halt_on_escalation(Rig(tmp_path))
    _no_plans(r, tool, reversibility=rev)
    await r.start()
    args = STOP_SPOOLER[1] if tool == STOP else {"name": "wuauserv"}
    try:
        (res,) = await r.batch((tool, args))
    finally:
        await r.pipeline.aclose()
    assert res.origin == "dispatched" and (res.verification, res.response) == (None, response)
    (entry,) = r.executor.ledger.report()["unknown"]
    assert entry["state"] == "dispatched" and r.pipeline.halted == halted
    assert r.events(kinds.SNAPSHOT_TAKEN) == [] and r.events(kinds.SETTLE_POLLED) == []


async def test_no_settle_spec_shadow_keeps_none(tmp_path):
    r = Rig(tmp_path, run_mode="bench", shadow=("snapshot", "settle_verify"))
    _no_plans(r, STOP)
    await r.start()
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (res.verification, res.response) == (None, None) and r.pipeline.halted is None


async def test_duplicate_does_not_copy_verification(tmp_path):
    r = await _rig(tmp_path)
    try:
        first, dup = await r.batch(STOP_SPOOLER, STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (first.verification, first.response) == ("verified", "allow")
    assert dup.text.startswith("duplicate of call c1") and (dup.verification, dup.response) == (None, None)
    assert len(r.model_dispatches()) == 1


async def test_shadow_verification_is_marked(tmp_path):
    r = await _rig(tmp_path, run_mode="bench", shadow=("settle_verify",))
    try:
        await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (done,) = r.events(kinds.VERIFICATION_COMPLETED)
    assert done.payload["shadow"] is True
    r2 = await _rig(tmp_path / "enforce")
    try:
        await r2.batch(STOP_SPOOLER)
    finally:
        await r2.pipeline.aclose()
    (done,) = r2.events(kinds.VERIFICATION_COMPLETED)
    assert "shadow" not in done.payload


def test_not_executed_over_kept_result_is_an_error():
    from gavel.intercept.batch import _from_outcome
    from gavel.intercept.contract import ToolOutcome, TransportResult

    reg = local_registry([])
    call = ToolCall.from_req(ToolCallReq(id="c1", name="word_count", args={"text": "a"}),
                             reg.manifest(("toy", "word_count")))
    tr = TransportResult("fine", False, {})
    res = _from_outcome(call, ToolOutcome(status="not_executed", transport=tr, dispatched_seq=3), (3, tr), None)
    assert res.is_error and res.text == "fine" and res.dispatched_seq == 3


class _RaisingApplies(SnapshotWrap):
    id = "raising_applies"

    def applies_to(self, ctx) -> bool:
        raise RuntimeError("applies_to broke")


async def test_applies_to_exception_is_a_host_error(tmp_path):
    r = Rig(tmp_path)
    r.pipeline.interceptors = (*r.pipeline.interceptors, _RaisingApplies(r.executor))
    await r.start()
    try:
        (res,) = await r.batch(("services_get", {"name": "Spooler"}))
    finally:
        await r.pipeline.aclose()
    assert res.is_error and res.text == "error: host_error:RuntimeError" and r.model_dispatches() == []
    (dec,) = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "raising_applies@1"]
    assert (dec["verdict"], dec["reason"], dec["effective"]) == ("Deny", "host_error:RuntimeError", "Deny")

"""No-bypass, property half (design 4.10 test 2).

Random batches over tools of random risk, random extra interceptors (in random modes, on top of the
required bundle in enforce) and random human decisions. For every call the transport receives:
(a) every required pre_tool_call gate logged a non-Deny decision.made for the exact dispatched args_hash,
(b) if anything escalated for that args_hash, a human approved a token bound to it,
(c) the call's final verdict was Allow/Warn, never Deny or Halt; and a batch stopper dispatches nothing.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from conftest import RecordingTransport, ScriptedApprovalPort
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from gavel.approval.port import ApprovalDecision
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.bundle import REQUIRED_BUNDLE_M2, required_interceptors
from gavel.intercept.contract import (
    Allow,
    Deny,
    Escalate,
    Halt,
    Hook,
    Kind,
    Principal,
    ToolCall,
    Transform,
    Warn,
)
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import TicketMint
from gavel.mcp.dispatch import DispatchRefused
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s")
TOOL_NAMES = ("t0", "t1", "t2", "t3")
SCHEMA = {
    "type": "object",
    "properties": {
        "n": {"type": "integer"},
        "flag": {"type": "boolean"},
        "targets": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["n"],
}
SPECS = [ToolSpec(name=n, description=f"tool {n}", input_schema=SCHEMA) for n in TOOL_NAMES]
# Per-call required gates: the REQUIRED_BUNDLE_M2 members on pre_tool_call (budget is a loop_tick gate).
REQUIRED_TOOL_GATES = {
    "manifest_gate@1", "tool_pin@1", "arg_validate@1", "approval_gate@1",
}
assert {g.split("@")[0] for g in REQUIRED_TOOL_GATES} == REQUIRED_BUNDLE_M2 - {"budget"}

KINDS = ("allow", "deny", "escalate", "raising", "slow", "transforming", "semantic", "halt")
CONDITIONS = ("always", "has_norm", "even_n")


def _fires(cond: str, args: dict) -> bool:
    if cond == "has_norm":
        return "norm" in args
    if cond == "even_n":
        return isinstance(args.get("n"), int) and args["n"] % 2 == 0
    return True


class RandomGate:
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    on_error = "deny"

    def __init__(self, idx: int, kind: str, mode: str, priority: int, cond: str) -> None:
        self.id = f"rnd{idx}_{kind}"
        self.what = kind
        self.mode = mode
        self.priority = priority
        self.cond = cond
        self.kind = Kind.TRANSFORM if kind in ("transforming", "semantic") else Kind.GATE
        self.timeout_s = 0.005 if kind == "slow" else 5.0

    def __repr__(self) -> str:
        return f"RandomGate({self.id}, {self.mode}, p{self.priority}, {self.cond})"

    async def evaluate(self, ctx):
        args = ctx.tool.args
        if not _fires(self.cond, args):
            return None
        match self.what:
            case "allow":
                return Allow()
            case "deny":
                return Deny("random_deny", "denied by random gate")
            case "escalate":
                return Escalate("random_escalate")
            case "halt":
                return Halt("random_halt")
            case "raising":
                raise RuntimeError("random gate failure")
            case "slow":
                await asyncio.sleep(0.05)
                return Allow()
            case "transforming":
                if "norm" in args:
                    return None
                return Transform(patch=[{"op": "add", "path": "/norm", "value": True}], reason="normalise")
            case "semantic":
                if "resolved" in args:
                    return None
                return Transform(
                    patch=[{"op": "add", "path": "/resolved", "value": 1}], reason="resolve", semantic=True
                )
        raise AssertionError(self.what)


n_values = st.one_of(
    st.integers(-5, 5),
    st.integers(-5, 5),
    st.integers(-5, 5).map(str),  # ArgValidate coerces these (a syntactic Transform)
    st.just("x"),  # invalid: ArgValidate denies
)
args_st = st.fixed_dictionaries(
    {"n": n_values},
    optional={
        "flag": st.sampled_from([True, False, "true", "false"]),
        "targets": st.lists(st.integers(0, 3), max_size=3),
    },
)
gates_st = st.lists(
    st.tuples(
        st.sampled_from(KINDS),
        st.sampled_from(("enforce", "shadow", "off")),
        st.integers(0, 100),
        st.sampled_from(CONDITIONS),
    ),
    max_size=4,
)
APPROVE = ApprovalDecision("approve", "human:p")
decision_st = st.one_of(  # weighted towards approve, so dispatch-after-approval paths are well sampled
    st.just(APPROVE),
    st.just(APPROVE),
    st.just(APPROVE),
    st.just(ApprovalDecision("reject", "human:p")),
    args_st.map(lambda a: ApprovalDecision("edit", "human:p", edited_args=a)),
)
scenario_st = st.fixed_dictionaries(
    {
        "risks": st.tuples(*(st.sampled_from(("read", "write", "destructive")) for _ in TOOL_NAMES)),
        "calls": st.lists(st.tuples(st.sampled_from((*TOOL_NAMES, "ghost")), args_st), min_size=1, max_size=4),
        "gates": gates_st,
        "decisions": st.lists(decision_st, max_size=6),
        "forger_key": st.binary(min_size=32, max_size=32),
    }
)


class RecordingPipeline(Pipeline):
    """Records each call's final (verdict, token, call, escalated), approvals included."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.decided = []
        self.forged_refusals = []

    async def _decide(self, call, ctx):
        out = await super()._decide(call, ctx)
        self.decided.append(out)
        return out


async def _run(scenario: dict, run_dir: Path):
    manifests = {
        n: ToolManifest(tool=n, server="s", risk=r, model_visible=True, category="c")
        for n, r in zip(TOOL_NAMES, scenario["risks"], strict=True)
    }
    extra = [RandomGate(i, *g) for i, g in enumerate(scenario["gates"])]
    log = EventLog.create(run_dir)
    transport = RecordingTransport()
    p = RecordingPipeline(
        [*required_interceptors(manifests, SPECS, Budgets(tokens=10**9), BudgetState()), *extra],
        log,
        PRINCIPAL,
        ScriptedApprovalPort(scenario["decisions"]),
        clock=lambda: 1000.0,
        transport=transport,
        manifests=manifests,
        specs=SPECS,
    )
    reqs = [ToolCallReq(id=f"c{i}", name=n, args=a) for i, (n, a) in enumerate(scenario["calls"])]
    try:
        await p.agent_startup()
        results = await p.tool_batch(reqs, step_id="st")
        # Outside the gate chain: a ticket from any other key, for any of these calls, never dispatches.
        before = len(transport.calls)
        for r in reqs:
            call = ToolCall.from_req(r, p._manifest(r.name))
            forged = TicketMint(scenario["forger_key"]).mint(call, None, log.run_id, "st")
            try:
                await p.run_wrap_tool(p._tool_ctx("st"), call, forged, None)
            except DispatchRefused as exc:
                p.forged_refusals.append(exc.reason)
        assert len(transport.calls) == before, "a forged ticket reached the transport"
        assert p.forged_refusals == ["ticket_invalid"] * len(reqs)
    finally:
        log.close()
    return p, log, transport, results


def _stops(decided) -> bool:
    """Design 4.8 / R26: a Halt, or an escalation that did not end allowed, cancels the whole batch."""
    verdict, _, _, escalated = decided
    return isinstance(verdict, Halt) or (escalated and not isinstance(verdict, Allow | Warn))


def _check(p: RecordingPipeline, log: EventLog, transport: RecordingTransport, results) -> None:
    events = log.events
    dispatched = [e for e in events if e.kind == "tool.dispatched"]
    assert len(dispatched) == len(transport.calls)

    decisions = [e for e in events if e.kind == "decision.made" and e.payload["hook"] == "pre_tool_call"]
    approvals = [
        e for e in events
        if e.kind == "approval.resolved" and e.payload["action"] == "approve"
    ]

    if any(_stops(d) for d in p.decided):  # 4.8 barrier: a Halt or unapproved escalation runs nothing
        assert transport.calls == []

    for ev, (server, name, args) in zip(dispatched, transport.calls, strict=True):
        h = sha256_hex(args)
        assert ev.payload["tool"] == name and ev.payload["args_hash"] == h
        before = [d for d in decisions if d.seq < ev.seq and d.payload["args_hash"] == h]

        # (a) every required gate logged a non-Deny decision for exactly these args
        passed = {d.payload["interceptor"] for d in before if d.payload["effective"] != "Deny"}
        assert REQUIRED_TOOL_GATES <= passed, (name, args, REQUIRED_TOOL_GATES - passed)

        # (b) an escalation for these args was approved by a human, with a token bound to them
        if any(d.payload["effective"] == "Escalate" for d in before):
            assert any(
                a.seq < ev.seq and a.payload["token"]["args_hash"] == h for a in approvals
            ), (name, args)

        # (c) its final merged verdict allowed it; no Deny/Halt verdict for the same call
        finals = [d for d in p.decided if d[2].name == name and d[2].args_hash == h]
        assert finals, (name, args)
        assert all(isinstance(d[0], Allow | Warn) for d in finals), finals
        assert sum(1 for _, n, a in transport.calls if n == name and sha256_hex(a) == h) <= len(finals)

    # (c, converse) nothing whose final verdict is Deny/Halt reached the transport
    sent = {(n, sha256_hex(a)) for _, n, a in transport.calls}
    for verdict, _, call, _ in p.decided:
        if isinstance(verdict, Deny | Halt):
            assert (call.name, call.args_hash) not in sent, (verdict, call)


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(scenario=scenario_st)
def test_every_dispatch_passed_every_required_gate(scenario):
    with tempfile.TemporaryDirectory() as tmp:
        p, log, transport, results = asyncio.run(_run(scenario, Path(tmp) / "run"))
        _check(p, log, transport, results)
        kinds = {e.kind for e in log.events}
        event(f"dispatched={bool(transport.calls)}")
        event(f"dispatched_after_approval={bool(transport.calls) and 'approval.resolved' in kinds}")
        event(f"dispatched_after_transform={bool(transport.calls) and 'args.transformed' in kinds}")
        event(f"edited={any(e.payload.get('action') == 'edit' for e in log.events if e.kind == 'approval.resolved')}")
        assert len(results) == len(scenario["calls"])

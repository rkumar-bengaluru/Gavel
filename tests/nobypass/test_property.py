"""No-bypass, property half (design 4.10 test 2).

Random batches over tools of random risk, random extra interceptors (in random modes, on top of the
required bundle in enforce) and random human decisions. The oracle is derived from the scenario (every random
gate is a pure function of the args it sees) and the log, never from the pipeline's own verdicts. For every
call the transport receives, keyed by (tool, args_hash):
(a) every required pre_tool_call gate logged a non-Deny decision.made for exactly that tool and args,
(b) if the scenario requires a human for those args, an approval token bound to them was issued first,
(c) no enforce gate of a denying kind fires on those args, the args are schema-valid, no enforce Deny/Halt
    was logged for them; and a batch with a rejection, Halt or failed escalation dispatches nothing (4.8).
With a (random) WinSim configured as windows-admin-mcp, every call that reaches it without a ticket must be a
harness read the shipped manifests declare (harness_read, owner decision 2) at its declared moment, with the
args it declares, preceded by its own tool.dispatched{purpose: harness_read}, or a confirm-flow sub-call
(pending_actions, confirm_action, cancel_action) preceded by its own tool.dispatched{purpose: confirm_flow} whose
parent is the ticketed model_call tool.dispatched of a confirm_id tool, under its approval (Task 12b); the
model's calls to it (services_list, services_get, services_stop) are held to (a)-(c) like any other. Every result the pipeline
reports as dispatched hangs off (dispatched_seq) a tool.dispatched for that tool, whose args_hash is that of the
args the receiver got.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path

from conftest import RecordingTransport, ScriptedApprovalPort, registry_of
from hypothesis import HealthCheck, event, example, given, settings
from hypothesis import strategies as st
from jsonschema import Draft7Validator, Draft202012Validator

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.rows import same_resource
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.ledger import OPEN, intent_key
from gavel.intercept.bundle import REQUIRED_BUNDLE, required_interceptors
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
)
from gavel.intercept.floor import floor_refusal
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import TicketMint
from gavel.mcp.dispatch import DispatchRefused
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ToolManifest, load_manifests
from gavel.tools.registry import pins_from_definitions
from gavel.tools.servers import ServerSpec

BASIC = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
WAM = "windows-admin-mcp"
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
# Per-call required gates: the REQUIRED_BUNDLE members on pre_tool_call (budget is a loop_tick gate; snapshot,
# rollback and settle_verify are wraps).
REQUIRED_TOOL_GATES = {
    "manifest_gate@1", "tool_pin@1", "arg_validate@2", "target_resolve@1", "policy_gate@1", "approval_gate@1",
    "ledger@1",
}
assert {g.split("@")[0] for g in REQUIRED_TOOL_GATES} == set(REQUIRED_BUNDLE) - {"budget", "snapshot", "rollback",
                                                                                  "settle_verify"}

WAM_READS = ("services_list", "services_get")  # model-visible reads served by WinSim
# services_stop, made model-visible here: a destructive confirm_id tool, so its calls run WAM's confirm flow.
WAM_TOOLS = (*WAM_READS, "services_stop")
CONFIRM_FLOW = ("pending_actions", "confirm_action", "cancel_action")  # sent only inside the Dispatcher's flow
PROBES = tuple(f"sim_probe_svc_{p}" for p in ("state", "config", "dependents", "recovery", "triggers"))
SHIPPED = load_manifests(MANIFEST_ROOT)  # their harness_read fields are the harness-read allowlist

DENYING = ("deny", "halt", "raising", "slow")  # an enforce gate of these kinds that fires never lets a call by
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
wam_args_st = st.one_of(
    st.just({}),
    st.fixed_dictionaries({}, optional={"status": st.sampled_from(("Running", "Stopped", "All", "Paused", 3)),
                                        "namePattern": st.sampled_from(("Spool*", "*", "nope"))}),
    st.fixed_dictionaries({"name": st.sampled_from(("Spooler", "nope", "*", 5))}),
    # services_stop's own shape: a real target and force, so the confirm flow runs (and is refused or cancelled)
    st.fixed_dictionaries({"name": st.sampled_from(("Spooler", "W32Time", "Fax")), "force": st.booleans()}),
    args_st,  # the t-tools' args: random extra keys and a "n" the random gates look at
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
        "wam": st.booleans(),
        # Without WinSim these are unknown tools (the floor stops them); with it they are dispatched to it.
        "wam_calls": st.lists(st.tuples(st.sampled_from(WAM_TOOLS), wam_args_st), max_size=2),
    }
)


def _wam_spec(server_calls: list, log: EventLog, clock: ManualClock | None = None) -> ServerSpec:
    """An in-process WinSim as windows-admin-mcp that records, per call, how many events preceded it. Its clock is
    the executor's, so settle (Task 13a) runs on virtual time."""
    scenario = load_scenario(BASIC, clock=clock if clock is not None else ManualClock(), seed=7)
    server = build_server(scenario, on_call=lambda name, args: server_calls.append((name, args, len(log.events))))
    return ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      inproc=server)


async def _run(scenario: dict, run_dir: Path):
    manifests = {
        n: ToolManifest(tool=n, server="s", risk=r, model_visible=True, category="c")
        for n, r in zip(TOOL_NAMES, scenario["risks"], strict=True)
    }
    extra = [RandomGate(i, *g) for i, g in enumerate(scenario["gates"])]
    log = EventLog.create(run_dir)
    transport = RecordingTransport()
    registry = registry_of(manifests, SPECS)
    server_calls: list = []
    servers = []
    clock = ManualClock()
    if scenario["wam"]:
        shipped = load_manifests(MANIFEST_ROOT)
        # the probes: SnapshotWrap and SettleVerifyWrap (13a); host_info: the startup elevation read (D25)
        for tool in ("config_get", "sim_probe_host_info", *WAM_TOOLS, *PROBES):
            registry.manifests[(WAM, tool)] = shipped[(WAM, tool)]
        registry.manifests[(WAM, "services_stop")] = shipped[(WAM, "services_stop")].model_copy(
            update={"model_visible": True})
        registry.pins = {**registry.pins, **pins_from_definitions(await Pipeline.list_definitions(_wam_spec([], log)))}
        servers.append(_wam_spec(server_calls, log, clock))
    ex = InProcessChangeExecutor(registry, clock=clock)
    p = Pipeline(
        [*required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), ex), *extra],
        log,
        PRINCIPAL,
        ScriptedApprovalPort(scenario["decisions"]),
        clock=lambda: 1000.0,
        transport=transport,
        registry=registry,
        servers=servers,
        executor=ex,
    )
    calls = [*scenario["calls"], *scenario["wam_calls"]]
    reqs = [ToolCallReq(id=f"c{i}", name=n, args=a) for i, (n, a) in enumerate(calls)]
    try:
        await p.agent_startup()
        results = await p.tool_batch(reqs, step_id="st")
        # Outside the gate chain: a ticket from any other key, for any of these calls, never dispatches.
        before = (len(transport.calls), len(server_calls))
        refusals, expected = [], []
        for i in p.interceptors:  # the forged-ticket check is the Dispatcher's: no snapshot or settle probes
            if i.id in ("snapshot", "rollback", "settle_verify"):
                i.mode = "off"
        for r in reqs:
            call = ToolCall.from_req(r, p._manifest(r.name))
            floor = floor_refusal(call, registry)  # the floor sits before the ticket check in the closure
            expected.append(floor[0] if floor is not None else "ticket_invalid")
            if call.manifest.risk != "read":  # the executor's backstop runs before any ticket check
                open_entry = p.executor.ledger.entry(intent_key(log.run_id, call.name, call.args, None))
                if open_entry is not None and open_entry.state in OPEN:
                    expected[-1] = "unknown_outcome_open"
                elif any(e["server"] == call.server and same_resource(call, e["target"])
                         for e in p.executor.ledger.report()["unknown"]):
                    expected[-1] = "open_ledger_same_resource"  # an open entry of this step on the same resource
                elif p.executor.host_elevated(call.server) is not True:
                    expected[-1] = "not_elevated"  # then the precheck (D25): a server with no host facts
            forged = TicketMint(scenario["forger_key"]).mint(call, None, log.run_id, "st")
            try:
                await p.run_wrap_tool(p._tool_ctx("st"), call, forged, None)
            except DispatchRefused as exc:
                refusals.append(exc.reason)
        assert (len(transport.calls), len(server_calls)) == before, "a forged ticket reached a transport"
        assert refusals == expected
    finally:
        await p.aclose()
        log.close()
    schemas = {name: d.input_schema for (server, name), d in registry.definitions.items() if server == WAM}
    return log, transport, results, server_calls, schemas, p


def _check_safe_change(log: EventLog, pipeline: Pipeline, results: list) -> None:
    """Task 13a: every mutating model call that was dispatched (the bundle enforces) was snapshotted before it when
    its manifest declares a snapshot plan, and afterwards its ledger entry is closed, or still open and the run is
    halted for the human (6.7 escalation) or the call's response was planned as unknown."""
    events = log.events
    by_call = {r.call_id: r for r in results}
    # Task 14: a post-execution card answered anything but approve, or a halt_escalate one whatever the answer,
    # halts the run: no model call is dispatched after it.
    post = {e.payload["approval_id"]: e.payload["response"] for e in events
            if e.kind == "approval.requested" and e.payload.get("kind") == "post_execution"}
    for res in (e for e in events if e.kind == "approval.resolved" and e.payload["approval_id"] in post):
        if res.payload["action"] != "approve" or post[res.payload["approval_id"]] == "halt_escalate":
            assert _accepted_halt(pipeline.halted), (pipeline.halted, res.payload)
            later = [e for e in events if e.seq > res.seq and e.kind == "tool.dispatched"
                     and e.payload["purpose"] == "model_call"]
            assert later == [], (res.payload, [e.payload for e in later])
    for ev in (e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call"):
        manifest = pipeline.registry.resolve(ev.payload["tool"])
        if manifest is None or manifest[1].risk == "read":
            continue
        if manifest[1].snapshot is not None:
            assert any(s.kind == "snapshot.taken" and s.payload["call_id"] == ev.payload["call_id"]
                       and s.seq < ev.seq for s in events), ev.payload
        entry = pipeline.executor.ledger.entry(ev.payload["intent_key"])
        assert entry is not None, ev.payload
        if entry.state in OPEN:
            r = by_call.get(ev.payload["call_id"])
            response = r.response if r is not None else None
            assert _accepted_halt(pipeline.halted) or response in ("ledger_receipt", "ledger_escalate"), (
                ev.payload, entry.state, pipeline.halted, response)


# The output gate's halt when an entry is still open (LedgerGate at Hook.OUTPUT, gavel/intercept/builtin/ledger_gate.py).
OPEN_LEDGER_HALT = "unknown_outcomes_open"


def _accepted_halt(halted: str | None) -> bool:
    """A halt that leaves an entry open is the human's (6.7 escalation) or the output gate's, nothing else."""
    return halted is not None and (halted.startswith("escalated:") or halted == OPEN_LEDGER_HALT)


def _post_exec_refusals(events: list) -> list:
    """The post-execution cards nobody could be asked about: no port or no escalation left (Task 14, M3c Task 8)."""
    return [e for e in events if e.kind == "decision.made" and e.payload["hook"] == "post_tool_call"
            and e.payload["interceptor"] in ("escalation_budget@1", "no_approval_port@1")]


VALID = Draft202012Validator(SCHEMA)


def _check_unticketed(log: EventLog, server_calls: list) -> list:
    """Every call that reached the server is one of (4.10 #2): a harness read the shipped manifests declare,
    logged just before it; a confirm-flow sub-call, logged just before it as tool.dispatched{purpose:
    confirm_flow} parented to the ticketed model_call tool.dispatched of a confirm_id tool; or a model call,
    paired with its own ticketed tool.dispatched. Returns the model calls, each with its tool.dispatched."""
    events = log.events
    reads = [e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "harness_read"]
    model_calls = [c for c in server_calls if c[0] in WAM_TOOLS]
    flow = [c for c in server_calls if c[0] in CONFIRM_FLOW]
    harness = [c for c in server_calls if c[0] not in WAM_TOOLS and c[0] not in CONFIRM_FLOW]
    assert len(reads) == len(harness), server_calls
    for read, (name, args, n_before) in zip(reads, harness, strict=True):
        prior = events[n_before - 1]  # the last event written before the call reached the server
        assert prior is read and "ticket_id" not in prior.payload
        declared = SHIPPED[(prior.payload["server"], prior.payload["tool"])].harness_read
        assert declared is not None and prior.payload["reason"] == declared.at and set(args) == set(declared.args)
        assert prior.payload["tool"] == name and prior.payload["args_hash"] == sha256_hex(args)
        assert all(isinstance(v, str) and re.fullmatch(declared.args[k], v) for k, v in args.items()), args
    subs = [e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "confirm_flow"]
    assert len(subs) == len(flow), (subs, flow)
    for sub, (name, args, n_before) in zip(subs, flow, strict=True):
        assert events[n_before - 1] is sub  # a confirm-flow batch is sequential: its own record came just before
        assert sub.payload["tool"] == name and sub.payload["args_hash"] == sha256_hex(args)
        parent = events[sub.parent_seq]
        assert parent.kind == "tool.dispatched" and parent.payload["purpose"] in ("model_call", "rollback")
        assert SHIPPED[(WAM, parent.payload["tool"])].native_gate == "confirm_id"
        assert parent.payload["ticket_id"] and sub.payload["ticket_id"] == parent.payload["ticket_id"]
        assert sub.approval_id == parent.approval_id is not None  # under the parent's approval
    # A concurrent read batch may write a sibling's tool.dispatched before this call reaches the server, so a
    # model call is matched to an unused ticketed tool.dispatched written before it, for that tool and args.
    unused = [e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call"
              and e.payload["tool"] in WAM_TOOLS]
    paired = []
    for name, args, n_before in model_calls:
        ev = next(e for e in unused if e.seq < n_before and e.payload["tool"] == name
                  and e.payload["args_hash"] == sha256_hex(args))
        assert ev.payload["ticket_id"]
        unused.remove(ev)
        paired.append((ev, name, args))
    assert unused == [], "a model call to WinSim was logged as dispatched but never reached it"
    return paired


def _check_provenance(log: EventLog, results: list, received: list) -> None:
    """Every result reported as dispatched hangs off a tool.dispatched for that tool, whose args_hash is that of
    the args the receiver got; any other result claims no dispatch."""
    by_seq = {ev.seq: (ev, name, args) for ev, name, args in received}
    for r in results:
        if r.origin != "dispatched":
            assert r.server is None, r
            if r.dispatched_seq is not None:  # the harness wrote the result of a call that was dispatched
                # (the confirm flow's pending_action_mismatch, a wrap failure after the dispatch: Task 12a/12b)
                assert r.origin == "harness" and r.dispatched_seq in by_seq, r
                assert by_seq[r.dispatched_seq][1] == r.name, r
            continue
        assert r.dispatched_seq in by_seq, r
        ev, name, args = by_seq[r.dispatched_seq]
        assert ev.kind == "tool.dispatched" and ev.payload["purpose"] == "model_call"
        assert ev.payload["tool"] == r.name == name and ev.payload["args_hash"] == sha256_hex(args)


def _check(
    scenario: dict, log: EventLog, transport: RecordingTransport, server_calls: list, results: list, schemas: dict
) -> None:
    risk = dict(zip(TOOL_NAMES, scenario["risks"], strict=True)) | (
        dict.fromkeys(WAM_READS, "read") | {"services_stop": "destructive"} if scenario["wam"] else {}
    )
    validators = {n: VALID for n in TOOL_NAMES} | {n: Draft7Validator(s) for n, s in schemas.items()}
    enforce = [g for g in scenario["gates"] if g[1] == "enforce"]  # (kind, mode, priority, cond)
    events = log.events
    wam_received = _check_unticketed(log, server_calls)
    # config_get and host_info at startup, and no other harness read but the safe-change probes (reason "probe")
    flow = [c for c in server_calls if c[0] in CONFIRM_FLOW]
    probes = [c for c in server_calls if c[0] in PROBES]
    assert len(server_calls) - len(wam_received) - len(flow) - len(probes) == (2 if scenario["wam"] else 0)
    dispatched = [e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call"]
    assert all(e.payload["ticket_id"] for e in dispatched)  # every other transport call: the existing rule
    local = [e for e in dispatched if e.payload["tool"] not in WAM_TOOLS]
    assert len(local) == len(transport.calls)
    received = [(ev, name, args) for ev, (_, name, args) in zip(local, transport.calls, strict=True)] + wam_received
    assert len(received) == len(dispatched)
    _check_provenance(log, results, received)

    decisions = [e for e in events if e.kind == "decision.made" and e.payload["hook"] == "pre_tool_call"]
    # Post-execution escalation cards (Task 14) are asked after a dispatch: they mint no token and are no barrier.
    post = {e.payload["approval_id"] for e in events
            if e.kind == "approval.requested" and e.payload.get("kind") == "post_execution"}
    resolved = [e for e in events if e.kind == "approval.resolved" and e.payload["approval_id"] not in post]
    tokens = [(e.seq, e.payload["token"]) for e in resolved if e.payload["action"] == "approve"]

    # 4.8 barrier, from the log: a human rejection (or a failed port), a Halt, or an escalation refused for
    # budget stops the whole batch before anything is dispatched. A post-execution card refused for budget or no
    # port (Task 14) is logged under post_tool_call, after its own call's model_call dispatch: it halts the run
    # but is no pre-dispatch barrier.
    ran = {e.payload["call_id"]: e.seq for e in events
           if e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call"}
    stopped = (
        any(e.payload["action"] not in ("approve", "edit") for e in resolved)
        or any(d.payload["effective"] == "Halt" for d in decisions)
        or any(d.payload["interceptor"] == "escalation_budget@1" for d in decisions)
    )
    for d in _post_exec_refusals(events):  # it follows its call's dispatch and halts the run: nothing more runs
        assert ran.get(d.payload["call_id"], d.seq) < d.seq, d.payload
        assert d.payload["effective"] == "Deny", d.payload
        assert not [e for e in events if e.seq > d.seq and e.kind == "tool.dispatched"
                    and e.payload["purpose"] == "model_call"], d.payload
    if stopped:
        assert received == [], "a sibling ran although the batch was stopped"

    for ev, name, args in received:
        h = sha256_hex(args)
        assert ev.payload["tool"] == name and ev.payload["args_hash"] == h
        assert name in risk, f"unknown tool {name} dispatched"
        mine = [d for d in decisions if d.seq < ev.seq and d.payload["tool"] == name and d.payload["args_hash"] == h]

        # (a) every required gate logged a non-Deny decision for exactly this tool and these args
        passed = {d.payload["interceptor"] for d in mine if d.payload["effective"] != "Deny"}
        assert REQUIRED_TOOL_GATES <= passed, (name, args, REQUIRED_TOOL_GATES - passed)

        # (c) scenario oracle: the args are what ArgValidate accepts, and no enforce gate of a denying kind
        # fires on them; no enforce Deny/Halt was recorded for them either.
        assert validators[name].is_valid(args), (name, args)
        firing = [g for g in enforce if _fires(g[3], args)]
        assert not [g for g in firing if g[0] in DENYING], (name, args, firing)
        if any(g[0] == "transforming" for g in firing):
            assert "norm" in args, (name, args)
        if any(g[0] == "semantic" for g in firing):
            assert "resolved" in args, (name, args)
        assert not [d for d in mine if d.payload["effective"] in ("Deny", "Halt")], (name, args)

        # (b) scenario oracle: a destructive tool, an enforce escalate gate firing on these args, or a semantic
        # resolution on a non-read tool needs a human approval token bound to exactly this tool and these args
        needs_human = (
            risk[name] == "destructive"
            or any(g[0] == "escalate" for g in firing)
            or (risk[name] != "read" and "resolved" in args)
        )
        if needs_human:
            assert any(
                seq < ev.seq and tok["tool"] == name and tok["args_hash"] == h for seq, tok in tokens
            ), (name, args)


POST_EXEC_EXAMPLE = {
    "risks": ("read", "destructive", "read", "write"),
    "calls": [("t1", {"n": 0}), ("t3", {"n": 0}), ("t1", {"n": 0, "flag": True})],
    "gates": [],
    "decisions": [ApprovalDecision("edit", "human:p", edited_args={"n": 0}), *[APPROVE] * 4],
    "forger_key": bytes(32),
    "wam": False,
    "wam_calls": [],
}


def test_post_exec_example_logs_post_tool_call_refusal():
    """The Task 14 example really exercises the post-execution rule: its budget refusal is found under
    post_tool_call (so the oracle's post-execution checks are not vacuous)."""
    with tempfile.TemporaryDirectory() as tmp:
        log, transport, results, server_calls, schemas, pipeline = asyncio.run(_run(POST_EXEC_EXAMPLE, Path(tmp) / "run"))
        refusals = _post_exec_refusals(log.events)
        assert [d.payload["interceptor"] for d in refusals] == ["escalation_budget@1"]
        assert pipeline.halted is not None and pipeline.halted.startswith("escalated:")
        _check(POST_EXEC_EXAMPLE, log, transport, server_calls, results, schemas)
        _check_safe_change(log, pipeline, results)


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(scenario=scenario_st)
@example(  # review finding: a read call and an edited destructive call with identical args (key by tool too)
    scenario={
        "risks": ("read", "read", "read", "destructive"),
        "calls": [("t0", {"n": 0}), ("t3", {"n": 0})],
        "gates": [],
        "decisions": [ApprovalDecision("edit", "human:p", edited_args={"n": 1}), APPROVE],
        "forger_key": b"\0" * 32,
        "wam": True,
        "wam_calls": [("services_list", {"status": "Running"}), ("services_get", {"name": "Spooler"})],
    }
)
@example(  # Task 14 regression: the budget refuses a post-execution card after three dispatches (no pre-dispatch
    # barrier); the run halts and nothing more is dispatched
    scenario=POST_EXEC_EXAMPLE
)
@example(  # Task 12b: a destructive confirm_id call runs WAM's confirm flow under its ticket and approval
    scenario={
        "risks": ("read", "write", "read", "read"),
        "calls": [("t1", {"n": 1})],
        "gates": [],
        "decisions": [APPROVE, APPROVE, APPROVE],
        "forger_key": bytes(32),
        "wam": True,
        "wam_calls": [("services_stop", {"name": "Spooler", "force": True}), ("services_get", {"name": "Fax"})],
    }
)
@example(  # a pending_action_mismatch: the harness writes the result of a dispatched call (it keeps its seq)
    scenario={
        "risks": ("read", "read", "read", "read"), "calls": [("t0", {"n": "x"})],
        "gates": [("transforming", "enforce", 0, "always")], "decisions": [APPROVE], "forger_key": bytes(32),
        "wam": True, "wam_calls": [("services_stop", {"name": "Spooler"})],
    }
)
def test_every_dispatch_passed_every_required_gate(scenario):
    with tempfile.TemporaryDirectory() as tmp:
        log, transport, results, server_calls, schemas, pipeline = asyncio.run(_run(scenario, Path(tmp) / "run"))
        _check(scenario, log, transport, server_calls, results, schemas)
        _check_safe_change(log, pipeline, results)
        kinds = {e.kind for e in log.events}
        event(f"dispatched={bool(transport.calls)}")
        event(f"wam={scenario['wam']}")
        event(f"wam_model_call_dispatched={any(c[0] in WAM_TOOLS for c in server_calls)}")
        event(f"confirm_flow={any(c[0] == 'confirm_action' for c in server_calls)}")
        event(f"dispatched_after_approval={bool(transport.calls) and 'approval.resolved' in kinds}")
        event(f"dispatched_after_transform={bool(transport.calls) and 'args.transformed' in kinds}")
        event(f"edited={any(e.payload.get('action') == 'edit' for e in log.events if e.kind == 'approval.resolved')}")
        assert len(results) == len(scenario["calls"]) + len(scenario["wam_calls"])

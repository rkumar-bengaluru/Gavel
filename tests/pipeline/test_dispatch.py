import asyncio
import dataclasses
import json
import time

import pytest
from conftest import ScriptedApprovalPort, reconcile_open, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.core.events import EventLog
from gavel.intercept.contract import (
    ApprovalToken,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    Substitute,
    ToolCall,
    Transform,
    result_text,
)
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import TicketMint
from gavel.mcp.dispatch import DispatchRefused
from gavel.models.base import ToolCallReq
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


def manifest(name, risk):
    return ToolManifest(tool=name, server="s", risk=risk, model_visible=True, category="c")


MANIFESTS = {
    "r1": manifest("r1", "read"),
    "r2": manifest("r2", "read"),
    "w": manifest("w", "write"),
    "d": manifest("d", "destructive"),
}


class RecordingTransport:
    def __init__(self, delay=0.0):
        self.calls = []
        self.seqs = []
        self.delay = delay

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        self.calls.append((server, name, args))
        self.seqs.append(dispatched_seq)
        if self.delay:
            await asyncio.sleep(self.delay)
        return result_text({"ok": name})


class G:
    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 50

    def __init__(self, id, fn):
        self.id = id
        self.fn = fn

    async def evaluate(self, ctx):
        return self.fn(ctx.tool)


def escalate_destructive(call):
    return Escalate("destructive") if call.manifest.risk == "destructive" else None


class W:
    kind = Kind.WRAP
    version = "1"
    hooks = frozenset({Hook.WRAP_TOOL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, priority, record=None, before=None, substitute=None):
        self.id = id
        self.priority = priority
        self.record = record if record is not None else []
        self.before = before
        self.substitute = substitute

    async def around(self, ctx, call_next):
        self.record.append(("enter", self.priority))
        if self.before:
            self.before()
        if self.substitute is not None:
            return Substitute(self.substitute, "replayed")
        out = await call_next(ctx)
        self.record.append(("exit", self.priority))
        return out


def make(tmp_path, interceptors=(), decisions=(), clock=None, transport=None):
    log = EventLog.create(tmp_path / "run")
    port = ScriptedApprovalPort(decisions)
    t = transport or RecordingTransport()
    p = Pipeline(
        list(interceptors), log, PRINCIPAL, port,
        clock=clock or (lambda: 1000.0), transport=t, registry=registry_of(MANIFESTS),
    )
    return p, log, port, t


def req(id, name, **args):
    return ToolCallReq(id=id, name=name, args=args)


def make_call(name="w", **args):
    return ToolCall.from_req(req("c1", name, **args), MANIFESTS[name])


def make_ctx():
    return InterceptContext(
        hook=Hook.WRAP_TOOL, run_id="r", step_id="st", seq=0, mode="live",
        principal=PRINCIPAL, actor="harness", on_behalf_of="u",
    )


def dispatch_denies(log):
    return [
        e.payload["reason"] for e in log.events
        if e.kind == "decision.made" and e.payload["interceptor"] == "dispatch@1"
    ]


async def test_forged_ticket_refused(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    forged = TicketMint(b"k" * 32).mint(call, None, log.run_id, "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call, forged, None)
    assert e.value.reason == "ticket_invalid"
    assert t.calls == []
    assert dispatch_denies(log) == ["ticket_invalid"]


async def test_tampered_ticket_field_refused(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    tampered = dataclasses.replace(ticket, tool="d")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call, tampered, None)
    assert e.value.reason == "ticket_invalid" and t.calls == []


async def test_ticket_single_use(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    out = await p.run_wrap_tool(make_ctx(), call, ticket, None)
    assert out.status == "unknown" and out.transport.text == '{"ok": "w"}' and not out.transport.is_error
    assert out.dispatched_seq == next(e.seq for e in log.events if e.kind == "tool.dispatched")
    await reconcile_open(p)  # else the open ledger entry refuses the repeat first (unknown_outcome_open)
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call, ticket, None)
    assert e.value.reason == "ticket_reused"
    assert len(t.calls) == 1
    dispatched = [e for e in log.events if e.kind == "tool.dispatched"]
    assert len(dispatched) == 1
    assert dispatched[0].payload["args_hash"] == call.args_hash
    assert dispatched[0].payload["ticket_id"] == ticket.ticket_id
    assert dispatch_denies(log) == ["ticket_reused"]


async def test_args_changed_after_mint_refused(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    changed = dataclasses.replace(call, args={"x": 2})  # stale args_hash: the dispatcher must recompute
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), changed, ticket, None)
    assert e.value.reason == "args_mismatch" and t.calls == []
    deny = [e for e in log.events if e.kind == "decision.made"][-1]
    assert deny.payload["verdict"] == "Deny" and deny.payload["hook"] == "gavel.wrap_tool"


async def test_expired_token_refused(tmp_path):
    now = [1000.0]
    advance = W("tick", 10, before=lambda: now.__setitem__(0, now[0] + 301))
    p, log, _, t = make(
        tmp_path,
        [G("approve", escalate_destructive), advance],
        [ApprovalDecision("approve", "human:x")],
        clock=lambda: now[0],
    )
    [res] = await p.tool_batch([req("c1", "d", x=1)], step_id="st")
    assert res.is_error and res.text == "error: approval_expired"
    assert t.calls == []
    assert dispatch_denies(log) == ["approval_expired"]


async def test_approval_ticket_requires_matching_token(tmp_path):
    p, log, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("approve", "h")])
    call = make_call("d", x=1)
    ctx = dataclasses.replace(make_ctx(), hook=Hook.PRE_TOOL_CALL)
    dec = await p.evaluate_tool_call(call, ctx)
    _, token, final = await p.resolve_escalation(call, dec.escalations, ctx)
    ticket = p._ticket_mint.mint(final, token, log.run_id, "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), final, ticket, None)
    assert e.value.reason == "approval_mismatch"
    await p.run_wrap_tool(make_ctx(), final, ticket, token)  # the ticket was not consumed by the refusal
    await reconcile_open(p)  # else the open ledger entry refuses the repeat first (unknown_outcome_open)
    ticket2 = p._ticket_mint.mint(final, token, log.run_id, "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), final, ticket2, token)
    assert e.value.reason == "approval_reused"
    assert len(t.calls) == 1


async def test_reads_run_concurrently(tmp_path):
    p, _, _, t = make(tmp_path, transport=RecordingTransport(delay=0.2))
    start = time.perf_counter()
    results = await p.tool_batch([req("a", "r1", q=1), req("b", "r2", q=2)], step_id="st")
    assert time.perf_counter() - start < 0.35
    assert [r.text for r in results] == [json.dumps({"ok": "r1"}), json.dumps({"ok": "r2"})]
    assert [r.call_id for r in results] == ["a", "b"] and not any(r.is_error for r in results)
    assert len(t.calls) == 2


async def test_barrier_no_dispatch_before_all_evaluated(tmp_path):
    p, log, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("reject", "h")])
    results = await p.tool_batch([req("A", "w", x=1), req("B", "d", y=2)], step_id="st")
    assert t.calls == []
    assert all(r.is_error for r in results)
    assert results[0].text == "cancelled: sibling rejected"
    assert results[1].text == "rejected_by_human"
    assert not [e for e in log.events if e.kind == "tool.dispatched"]


async def test_barrier_approve_dispatches_in_model_order_after_approval(tmp_path):
    p, log, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("approve", "h")])
    results = await p.tool_batch([req("A", "w", x=1), req("B", "d", y=2)], step_id="st")
    assert [c[1] for c in t.calls] == ["w", "d"]
    assert not any(r.is_error for r in results)
    kinds = [e.kind for e in log.events]
    assert kinds.index("approval.resolved") < kinds.index("tool.dispatched")


async def test_ordinary_deny_affects_only_its_call(tmp_path):
    deny_w = G("deny", lambda c: Deny("nope", "not allowed here") if c.name == "w" else None)
    p, _, _, t = make(tmp_path, [deny_w])
    results = await p.tool_batch([req("A", "w", x=1), req("B", "r1", y=2)], step_id="st")
    assert results[0].is_error and results[0].text == "not allowed here"
    assert not results[1].is_error
    assert [c[1] for c in t.calls] == ["r1"]


async def test_duplicates_run_once(tmp_path):
    p, _, _, t = make(tmp_path)
    results = await p.tool_batch([req("A", "w", x=1), req("B", "w", x=1)], step_id="st")
    assert len(t.calls) == 1
    assert [r.call_id for r in results] == ["A", "B"]
    assert results[1].text == f"duplicate of call A; not executed again. Result of that call: {results[0].text}"
    assert not results[1].is_error


async def test_parse_error_never_dispatched(tmp_path):
    p, log, _, t = make(tmp_path)
    bad = ToolCallReq(id="A", name="r1", raw_args="{", parse_error="bad json")
    results = await p.tool_batch([bad, req("B", "r1", y=1)], step_id="st")
    assert results[0].is_error and results[0].text == "error: could not parse arguments: bad json"
    assert not results[1].is_error and len(t.calls) == 1
    parse = [e for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "parse@1"]
    assert parse[0].payload["reason"] == "parse_error"


async def test_unknown_tool_fails_closed(tmp_path):
    p, _, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("reject", "h")])
    [res] = await p.tool_batch([req("A", "mystery", x=1)], step_id="st")
    assert res.is_error and t.calls == []


async def test_wrap_order(tmp_path):
    record = []
    p, _, _, t = make(tmp_path, [W("outer", 20, record), W("inner", 10, record)])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert not res.is_error and len(t.calls) == 1
    assert [pr for ev, pr in record if ev == "enter"] == [10, 20]
    assert [pr for ev, pr in record if ev == "exit"] == [20, 10]


async def test_wrap_substitute_skips_dispatch(tmp_path):
    p, _, _, t = make(tmp_path, [W("replay", 10, substitute={"words": 3})])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.text == json.dumps({"words": 3}) and t.calls == []


async def test_local_transport_and_key_never_logged(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, tools={"w": lambda a: {"n": a["x"]}}, registry=registry_of(MANIFESTS))
    [res] = await p.tool_batch([req("A", "w", x=7)], step_id="st")
    assert res.text == json.dumps({"n": 7})
    text = (tmp_path / "run" / "events.jsonl").read_text(encoding="utf-8")
    assert p._key.hex() not in text


# --- fix round 1 ---------------------------------------------------------------------------


class RaisingPort:
    async def request(self, card):
        raise RuntimeError("port down")


async def test_escalation_without_human_decision_stops_batch(tmp_path):
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline([G("approve", escalate_destructive)], log, PRINCIPAL, RaisingPort(),
                 transport=t, registry=registry_of(MANIFESTS))
    results = await p.tool_batch([req("A", "w", x=1), req("B", "d", y=2)], step_id="st")
    assert t.calls == []
    assert results[0].is_error and results[0].text == "cancelled: sibling rejected"
    assert results[1].is_error and results[1].text == "host_error:approval_port"


async def test_escalation_budget_deny_stops_batch(tmp_path):
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline([G("approve", escalate_destructive)], log, PRINCIPAL, ScriptedApprovalPort([]),
                 transport=t, registry=registry_of(MANIFESTS), max_escalations=0)
    results = await p.tool_batch([req("A", "w", x=1), req("B", "d", y=2)], step_id="st")
    assert t.calls == [] and results[0].text == "cancelled: sibling rejected"


async def test_unserialisable_result_is_error_not_crash(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, registry=registry_of(MANIFESTS),
                 tools={"w": lambda a: {"s": {1, 2}}, "r1": lambda a: {"ok": 1}})
    results = await p.tool_batch([req("A", "w", x=1), req("B", "r1", y=1)], step_id="st")
    assert results[0].is_error and results[0].text == "error: result not serialisable: TypeError"
    assert not results[1].is_error


async def test_unserialisable_substitute_is_error(tmp_path):
    p, _, _, t = make(tmp_path, [W("replay", 10, substitute={"s": {1}})])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.is_error and res.text == "error: result not serialisable: TypeError" and t.calls == []


async def test_structural_floor_hidden_and_unknown_tools(tmp_path):
    hidden = ToolManifest(tool="confirm_action", server="s", risk="read", model_visible=False, category="c")
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline([], log, PRINCIPAL, None, transport=t, registry=registry_of([*MANIFESTS.values(), hidden]))
    results = await p.tool_batch([req("A", "mystery", x=1), req("B", "confirm_action", y=1)], step_id="st")
    assert t.calls == []
    available = "Available tools: d, r1, r2, w"
    assert [r.text for r in results] == [f"Tool 'mystery' is not available. {available}",
                                         f"Tool 'confirm_action' is not available. {available}"]
    assert all(r.is_error for r in results)
    floor = [e.payload for e in log.events
             if e.kind == "decision.made" and e.payload["interceptor"] == "pipeline_floor@1"]
    assert [f["reason"] for f in floor] == ["tool_not_available"] * 2
    assert all(f["verdict"] == "Deny" for f in floor)


async def test_ticket_for_other_tool_same_args_refused(tmp_path):
    p, log, _, t = make(tmp_path)
    call_w = make_call("w", x=1)
    call_r = make_call("r1", x=1)
    assert call_w.args_hash == call_r.args_hash
    ticket = p._ticket_mint.mint(call_w, None, log.run_id, "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call_r, ticket, None)
    assert e.value.reason == "ticket_mismatch" and t.calls == []


async def test_ticket_from_other_run_refused(tmp_path):
    p, _, _, t = make(tmp_path)
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, "01OTHERRUN0000000000000000", "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call, ticket, None)
    assert e.value.reason == "ticket_mismatch" and t.calls == []


async def test_ticket_binds_server(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    assert ticket.server == "s"
    moved = dataclasses.replace(call, server="evil")
    p.executor.set_host_facts("evil", {"elevated": True})  # D25: past the elevation backstop, to the ticket check
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), moved, ticket, None)
    assert e.value.reason == "ticket_mismatch"
    remanifested = dataclasses.replace(call, manifest=call.manifest.model_copy(update={"server": "evil"}))
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), remanifested, ticket, None)
    assert e.value.reason == "ticket_mismatch" and t.calls == []


async def test_wrap_swapping_args_refused(tmp_path):
    class Swap(W):
        async def around(self, ctx, call_next):
            return await call_next(dataclasses.replace(ctx, tool=dataclasses.replace(ctx.tool, args={"x": 99})))

    p, log, _, t = make(tmp_path, [Swap("swap", 10)])
    call = make_call(x=1)
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    with pytest.raises(DispatchRefused) as e:
        await p.run_wrap_tool(make_ctx(), call, ticket, None)
    assert e.value.reason == "args_mismatch" and t.calls == []


async def test_decision_made_carries_tool_name(tmp_path):
    """Gate, floor and dispatcher decisions name the tool, so a log reader can key by (tool, args_hash)."""
    deny_w = G("deny", lambda c: Deny("nope") if c.name == "w" else None)
    p, log, _, _ = make(tmp_path, [deny_w])
    await p.tool_batch([req("A", "w", x=1), req("B", "mystery", x=1), req("C", "r1", x=1)], step_id="st")
    call = make_call(x=2)
    forged = TicketMint(b"k" * 32).mint(call, None, log.run_id, "st")
    with pytest.raises(DispatchRefused):
        await p.run_wrap_tool(make_ctx(), call, forged, None)
    made = [(e.payload["interceptor"], e.payload["tool"]) for e in log.events if e.kind == "decision.made"]
    assert ("deny@1", "w") in made and ("deny@1", "r1") in made
    assert ("pipeline_floor@1", "mystery") in made
    assert made[-1] == ("dispatch@1", "w")


# --- final review I3: fsync after tool.dispatched and before the transport call (design 3.2) ----


async def test_log_synced_after_dispatched_before_transport_call(tmp_path):
    order = []

    class OrderTransport:
        async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
            order.append(("transport", log.last.kind))
            return result_text({"ok": name})

    p, log, _, _ = make(tmp_path, transport=OrderTransport())
    real_sync = log.sync

    def spy_sync():
        order.append(("sync", log.last.kind if log.last else None))
        real_sync()

    log.sync = spy_sync
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert not res.is_error
    assert order[-2:] == [("sync", "tool.dispatched"), ("transport", "tool.dispatched")]


# --- final review I4: a result names who acted ---------------------------------------------------


async def test_result_actor_is_server_only_when_dispatched(tmp_path):
    deny_r2 = G("deny", lambda c: Deny("nope") if c.name == "r2" else None)
    p, _, _, t = make(tmp_path, [deny_r2])
    results = await p.tool_batch(
        [req("A", "r1", x=1), req("B", "r2", x=1), req("C", "ghost", x=1),
         ToolCallReq(id="D", name="r1", args=None, raw_args="{", parse_error="bad")],
        step_id="st",
    )
    assert [r.actor for r in results] == ["server:s", "harness", "harness", "harness"]
    assert len(t.calls) == 1


async def test_result_actor_server_when_transport_raises(tmp_path):
    class Boom:
        async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
            raise RuntimeError("tool broke")

    p, _, _, _ = make(tmp_path, transport=Boom())
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.is_error and res.actor == "server:s" and res.text == "error: RuntimeError: tool broke"
    assert (res.origin, res.transport_outcome) == ("dispatched", "protocol_error")


async def test_result_actor_harness_for_cancel_refusal_and_wrap_substitute(tmp_path):
    p, _, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("reject", "h")])
    results = await p.tool_batch([req("A", "w", x=1), req("B", "d", y=2)], step_id="st")
    assert [r.actor for r in results] == ["harness", "harness"] and t.calls == []

    class Swap(W):
        async def around(self, ctx, call_next):
            return await call_next(dataclasses.replace(ctx, tool=dataclasses.replace(ctx.tool, args={"x": 99})))

    p, _, _, t = make(tmp_path / "b", [Swap("swap", 10)])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.text == "error: args_mismatch" and res.actor == "harness"

    # A wrap that answers without reaching the server did not make the server act.
    p, _, _, t = make(tmp_path / "c", [W("sub", 10, substitute={"words": 3})])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.actor == "harness" and res.origin == "substituted" and t.calls == []


# --- final review cheap items: cancel keeps earlier errors; deep results are an error, not a crash ---


async def test_sibling_cancel_keeps_parse_and_floor_errors(tmp_path):
    p, _, _, t = make(tmp_path, [G("approve", escalate_destructive)], [ApprovalDecision("reject", "h")])
    results = await p.tool_batch(
        [ToolCallReq(id="P", name="w", args=None, raw_args="{", parse_error="bad json"),
         req("F", "ghost", x=1), req("A", "w", x=1), req("D", "d", y=2)],
        step_id="st",
    )
    assert results[0].text == "error: could not parse arguments: bad json"
    assert results[1].text == "Tool 'ghost' is not available. Available tools: d, r1, r2, w"
    assert results[2].text == "cancelled: sibling rejected"
    assert results[3].is_error and t.calls == []


def _deep(n=100_000):
    out: dict = {}
    for _ in range(n):
        out = {"a": out}
    return out


async def test_too_deep_result_is_error_not_crash(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, registry=registry_of(MANIFESTS), tools={"w": lambda a: _deep()})
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.is_error and res.text == "error: result not serialisable: RecursionError"


async def test_too_deep_substitute_is_error(tmp_path):
    p, _, _, t = make(tmp_path, [W("sub", 10, substitute=_deep())])
    [res] = await p.tool_batch([req("A", "w", x=1)], step_id="st")
    assert res.is_error and res.text == "error: result not serialisable: RecursionError" and t.calls == []


async def test_transport_receives_its_dispatched_seq(tmp_path):
    p, log, _, t = make(tmp_path)
    await p.tool_batch([req("a", "r1", q=1), req("b", "r2", q=2)], step_id="st")
    assert len(t.seqs) == 2
    for (_, name, _), seq in zip(t.calls, t.seqs, strict=True):
        event = log.events[seq]
        assert event.kind == "tool.dispatched" and event.payload["tool"] == name


async def test_dispatch_failure_cancels_later_siblings(tmp_path):
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline(
        [G("approve", escalate_destructive)], log, PRINCIPAL, ScriptedApprovalPort([ApprovalDecision("approve", "h")]),
        clock=lambda: 1000.0, dispatch_clock=lambda: 9000.0, transport=t, registry=registry_of(MANIFESTS),
    )
    results = await p.tool_batch([req("A", "d", x=1), req("B", "w", x=2)], step_id="st")
    assert results[0].text == "error: approval_expired"
    assert (results[1].call_id, results[1].text, results[1].is_error) == ("B", "cancelled: sibling dispatch failed", True)
    assert t.calls == []
    assert dispatch_denies(log) == ["approval_expired"]


async def test_dedupe_after_transform(tmp_path):
    def trim(call):
        text = call.args["text"]
        return Transform([{"op": "replace", "path": "/text", "value": text.strip()}], "trim") if text != text.strip() else None

    p, log, _, t = make(tmp_path, [G("trim", trim)])
    results = await p.tool_batch([req("A", "w", text="a b"), req("B", "w", text=" a b")], step_id="st")
    assert len(t.calls) == 1
    assert len([e for e in log.events if e.kind == "tool.dispatched"]) == 1
    assert [r.call_id for r in results] == ["A", "B"]
    assert results[1].text == f"duplicate of call A; not executed again. Result of that call: {results[0].text}"
    assert not results[1].is_error


async def test_refusal_envelope_uses_pipeline_step(tmp_path):
    p, log, _, t = make(tmp_path)
    call = make_call(x=1)
    token = ApprovalToken(
        approval_id="X", run_id=log.run_id, step_id="step-99", tool="w", args_hash=call.args_hash,
        manifest_hash="m", policy_hash="p", preview_hash="v", approver="h", expires_at=2000.0,
    )
    forged = TicketMint(b"k" * 32).mint(call, token, log.run_id, "step-99")
    with pytest.raises(DispatchRefused):
        await p.run_wrap_tool(make_ctx(), call, forged, token)
    [ev] = [e for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "dispatch@1"]
    assert ev.step_id == "st" and ev.approval_id is None
    assert ev.payload["ticket_step_id"] == "step-99" and ev.payload["ticket_approval_id"] == "X"
    assert t.calls == []


async def test_approved_duplicate_after_transform_not_executed_again(tmp_path):
    def trim(call):
        text = call.args["text"]
        return Transform([{"op": "replace", "path": "/text", "value": text.strip()}], "trim") if text != text.strip() else None

    p, log, _port, t = make(
        tmp_path, [G("trim", trim), G("approve", escalate_destructive)],
        [ApprovalDecision("approve", "h"), ApprovalDecision("approve", "h")],
    )
    results = await p.tool_batch([req("A", "d", text="a b"), req("B", "d", text=" a b")], step_id="st")
    assert len(t.calls) == 1
    assert len([e for e in log.events if e.kind == "tool.dispatched"]) == 1
    assert results[1].call_id == "B" and not results[1].is_error
    assert results[1].text == f"duplicate of call A; not executed again. Result of that call: {results[0].text}"
    # Pinned: both calls were escalated and approved before dedupe, so the log holds both approvals, one dispatch.
    granted = [e for e in log.events if e.kind == "approval.resolved"]
    assert len(granted) == 2


async def test_duplicate_of_post_transform_duplicate_gets_a_result(tmp_path):
    def trim(call):
        text = call.args["text"]
        return Transform([{"op": "replace", "path": "/text", "value": text.strip()}], "trim") if text != text.strip() else None

    p, _, _, t = make(tmp_path, [G("trim", trim)])
    calls = [req("c1", "r1", text="a b"), req("c2", "r1", text=" a b"), req("c3", "r1", text=" a b")]
    results = await p.tool_batch(calls, step_id="st")
    assert len(t.calls) == 1
    assert [r.call_id for r in results] == ["c1", "c2", "c3"]
    assert all("duplicate of call c1" in r.text for r in results[1:])

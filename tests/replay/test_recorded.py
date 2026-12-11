"""Replay identities and envelope fields of M3b Task 2a: deterministic ticket ids, call_id, transport, token clock."""

from __future__ import annotations

from conftest import FakeAdapter, ScriptedApprovalPort, make_response, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import (
    Deny,
    Escalate,
    Hook,
    Kind,
    Principal,
    Substitute,
    ToolCall,
    result_text,
)
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import TicketMint
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
MANIFESTS = {
    n: ToolManifest(tool=n, server="s", risk=r, model_visible=True, category="c")
    for n, r in (("r", "read"), ("d", "destructive"))
}


class Transport:
    async def call(self, server, name, args, *, dispatched_seq):
        return result_text({"ok": name})


class Gate:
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


class SubWrap:
    id = "sub"
    kind = Kind.WRAP
    version = "1"
    hooks = frozenset({Hook.WRAP_TOOL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 10

    async def around(self, ctx, call_next):
        await call_next(ctx)
        return Substitute({"replaced": True}, "test")


def make(tmp_path, interceptors=(), decisions=(), **kw):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline(
        list(interceptors), log, PRINCIPAL, ScriptedApprovalPort(decisions),
        clock=lambda: 1000.0, transport=Transport(), registry=registry_of(MANIFESTS), **kw,
    )
    return p, log


def req(id, name, **args):
    return ToolCallReq(id=id, name=name, args=args)


def of_kind(log, kind):
    return [e for e in log.events if e.kind == kind]


def test_ticket_ids_deterministic():
    call = ToolCall.from_req(req("c1", "r"), MANIFESTS["r"])
    other = ToolCall.from_req(req("c2", "r"), MANIFESTS["r"])
    a, b = TicketMint(b"a" * 32), TicketMint(b"b" * 32)
    seq = [(call, "st-1", "model_call"), (call, "st-1", "model_call"), (other, "st-1", "model_call"),
           (call, "st-1", "rollback"), (call, "st-2", "model_call")]
    ids_a = [a.mint(c, None, "run", s, purpose=p).ticket_id for c, s, p in seq]
    ids_b = [b.mint(c, None, "run", s, purpose=p).ticket_id for c, s, p in seq]
    assert ids_a == ids_b  # the key and the process do not matter
    assert len(set(ids_a)) == len(seq)  # a second mint for the same triple differs
    assert all(i.startswith("tk-") and len(i) == 3 + 24 for i in ids_a)
    assert a.mint(call, None, "run", "st-1").purpose == "model_call"


async def test_decision_made_carries_call_id(tmp_path):
    deny_d = Gate("deny", lambda c: Deny("no") if c.name == "d" else None)
    p, log = make(tmp_path, [deny_d])
    await p.tool_batch([req("cA", "r"), req("cB", "d"), ToolCallReq(id="cC", name="r", args=None, parse_error="bad"),
                        req("cD", "nope")], step_id="st-1")
    decisions = of_kind(log, "decision.made")
    got = {(e.payload["interceptor"], e.payload["tool"], e.payload["call_id"]) for e in decisions}
    assert ("deny@1", "r", "cA") in got and ("deny@1", "d", "cB") in got
    assert ("parse@1", "r", "cC") in got and ("pipeline_floor@1", "nope", "cD") in got
    assert all(isinstance(e.payload["call_id"], str) for e in decisions)


async def test_dispatch_refusal_decision_carries_call_id(tmp_path):
    p, log = make(tmp_path, [Gate("approve", lambda c: Escalate("x") if c.name == "d" else None)],
                  [ApprovalDecision("approve", "h")], dispatch_clock=lambda: 10**9)
    [res] = await p.tool_batch([req("cE", "d")], step_id="st-1")
    assert res.text == "error: approval_expired"
    [refusal] = [e for e in of_kind(log, "decision.made") if e.payload["interceptor"] == "dispatch@1"]
    assert refusal.payload["call_id"] == "cE"
    assert refusal.payload["token_checked_at"] == 10**9


async def test_tool_dispatched_carries_call_id(tmp_path):
    p, log = make(tmp_path)
    await p.tool_batch([req("cA", "r", q=1), req("cB", "r", q=2)], step_id="st-1")
    assert sorted(e.payload["call_id"] for e in of_kind(log, "tool.dispatched")) == ["cA", "cB"]


async def test_transport_field_only_when_model_text_differs(tmp_path):
    p, _ = make(tmp_path)
    [plain] = await p.tool_batch([req("a", "r")], step_id="st-1")
    assert plain.transport is None
    p2, _ = make(tmp_path / "two", [SubWrap()])
    [subbed] = await p2.tool_batch([req("a", "r")], step_id="st-1")
    assert subbed.origin == "substituted" and subbed.text == '{"replaced": true}'
    assert subbed.transport == {"text": '{"ok": "r"}', "is_error": False, "outcome": "returned"}


async def test_transport_field_reaches_tool_result_payload(tmp_path):
    profile = load_profile("qwen3-8b")
    call = ToolCallReq(id="c1", name="r", args={}, raw_args=None, parse_error=None)
    for wraps, expect in (([], False), ([SubWrap()], True)):
        d = tmp_path / str(expect)
        log = EventLog.create(d / "run")
        adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("done")])
        registry = registry_of(MANIFESTS)
        budgets = Budgets(tokens=profile.token_budget)
        p = Pipeline([*required_interceptors(registry, budgets, BudgetState()), *wraps], log, PRINCIPAL, ScriptedApprovalPort([]), clock=lambda: 1000.0,
                     transport=Transport(), registry=registry, adapter=adapter)
        await run("t", profile=profile, port=p, log=log, principal="u")
        [res] = of_kind(log, "tool.result")
        assert ("transport" in res.payload) is expect
        log.close()


async def test_token_checked_at_logged_only_with_approval(tmp_path):
    approve = Gate("approve", lambda c: Escalate("x") if c.name == "d" else None)
    p, log = make(tmp_path, [approve], [ApprovalDecision("approve", "h")], dispatch_clock=lambda: 1100.0)
    await p.tool_batch([req("cR", "r"), req("cD", "d")], step_id="st-1")
    by_call = {e.payload["call_id"]: e.payload for e in of_kind(log, "tool.dispatched")}
    assert "token_checked_at" not in by_call["cR"]
    assert by_call["cD"]["token_checked_at"] == 1100.0

"""Replay identities and envelope fields of M3b Task 2a: deterministic ticket ids, call_id, transport, token clock."""

from __future__ import annotations

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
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
from gavel.models.base import Message, ModelRefused, ModelRequest, ToolCallReq, request_hash
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayDivergence
from gavel.replay.recorded import RecordedAdapter
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
MANIFESTS = {
    n: ToolManifest(tool=n, server="s", risk=r, model_visible=True, category="c")
    for n, r in (("r", "read"), ("d", "destructive"))
}


class Transport:
    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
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
    profile = load_profile("test-frontier")
    call = ToolCallReq(id="c1", name="r", args={}, raw_args=None, parse_error=None)
    for wraps, expect in (([], False), ([SubWrap()], True)):
        d = tmp_path / str(expect)
        log = EventLog.create(d / "run")
        adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("done")])
        registry = registry_of(MANIFESTS)
        budgets = Budgets(tokens=profile.token_budget)
        ex = InProcessChangeExecutor(registry)
        p = Pipeline([*required_interceptors(registry, budgets, BudgetState(), ex), *wraps], log, PRINCIPAL, ScriptedApprovalPort([]), clock=lambda: 1000.0,
                     transport=Transport(), registry=registry, adapter=adapter, executor=ex)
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


# --- Task 2b: RecordedTransport serves each transport call by its dispatched_seq -------------------------


def _recording(tmp_path, results):
    """A recorded model call at seq 1 (its proposal at seq 0), then the given tool.result payloads, each
    with its parent_seq."""
    from gavel.core.canon import sha256_hex

    rec = EventLog.create(tmp_path / "rec")
    rec.append("tool.proposed", {"call_id": "c1", "name": "word_count", "args": {"text": "a"},
                                 "args_hash": sha256_hex({"text": "a"}), "parse_error": None},
               actor="model:m", on_behalf_of="u", step_id="step-1")
    rec.append("tool.dispatched", {"args_hash": sha256_hex({"text": "a"}), "ticket_id": "tk-x", "server": "toy",
                                   "tool": "word_count", "purpose": "model_call", "call_id": "c1"},
               actor="harness", on_behalf_of="u", step_id="step-1")
    for payload, parent in results:
        rec.append("tool.result", payload, actor="harness", on_behalf_of="u", step_id="step-1", parent_seq=parent)
    return rec


def _model_result(text, **extra):
    return {"call_id": "c1", "name": "word_count", "text": text, "is_error": False, "origin": "dispatched",
            "purpose": "model_call", "transport_outcome": "returned", **extra}


def test_recorded_transport_diverges_on_changed_args(tmp_path):
    import asyncio

    import pytest

    from gavel.intercept.contract import ReplayDivergence
    from gavel.mcp.recorded import RecordedTransport

    rec = _recording(tmp_path, [(_model_result('{"words": 1}'), 1)])
    t = RecordedTransport(rec.events, rec.blobs, replayed=rec.events)
    with pytest.raises(ReplayDivergence) as div:
        asyncio.run(t.call("toy", "word_count", {"text": "b"}, dispatched_seq=1))
    assert div.value.step == 1 and t.divergence is div.value
    with pytest.raises(ReplayDivergence):  # seq 0 is no tool.dispatched
        asyncio.run(t.call("toy", "word_count", {"text": "a"}, dispatched_seq=0))
    assert t.divergence is div.value  # the first one is kept
    assert asyncio.run(t.call("toy", "word_count", {"text": "a"}, dispatched_seq=1)).text == '{"words": 1}'


def test_recorded_transport_serves_transport_field_when_substituted(tmp_path):
    import asyncio

    from gavel.mcp.recorded import RecordedTransport

    sub = _model_result('{"replaced": true}', origin="substituted",
                        transport={"text": '{"words": 1}', "is_error": False, "outcome": "returned"})
    rec = _recording(tmp_path, [(sub, 0)])  # a substituted result hangs off its proposal (rule 3)
    tr = asyncio.run(RecordedTransport(rec.events, rec.blobs, replayed=rec.events).call("toy", "word_count", {"text": "a"},
                                                                   dispatched_seq=1))
    assert (tr.text, tr.is_error, tr.outcome) == ('{"words": 1}', False, "returned")


def test_recorded_transport_prefers_dispatcher_result(tmp_path):
    import asyncio

    from gavel.mcp.recorded import RecordedTransport

    def raw(purpose, text):
        return {"purpose": purpose, "server": "toy", "tool": "word_count", "text": text, "is_error": False,
                "transport_outcome": "timeout"}

    rec = _recording(tmp_path, [(_model_result("model-facing"), 1), (raw("rollback", "final"), 1),
                                (raw("confirm_flow", "first request"), 1)])
    tr = asyncio.run(RecordedTransport(rec.events, rec.blobs, replayed=rec.events).call("toy", "word_count", {"text": "a"},
                                                                   dispatched_seq=1))
    assert (tr.text, tr.outcome) == ("first request", "timeout")  # rule 1 over rule 2; confirm_flow over rollback


def test_recorded_transport_diverges_on_another_purpose(tmp_path):
    """The purpose comes from the replay's own tool.dispatched at that seq: never taken on trust."""
    import asyncio
    import dataclasses

    import pytest

    from gavel.intercept.contract import ReplayDivergence
    from gavel.mcp.recorded import RecordedTransport

    rec = _recording(tmp_path, [(_model_result('{"words": 1}'), 1)])
    mine = list(rec.events)
    mine[1] = dataclasses.replace(mine[1], payload={**mine[1].payload, "purpose": "rollback"})
    with pytest.raises(ReplayDivergence) as div:
        asyncio.run(RecordedTransport(rec.events, rec.blobs, replayed=mine).call(
            "toy", "word_count", {"text": "a"}, dispatched_seq=1))
    assert div.value.got[2] == "rollback" and div.value.expected[2] == "model_call"
    with pytest.raises(ReplayDivergence):  # no replayed tool.dispatched at that seq at all
        asyncio.run(RecordedTransport(rec.events, rec.blobs, replayed=[]).call(
            "toy", "word_count", {"text": "a"}, dispatched_seq=1))


def test_mint_clock_serves_the_exact_recorded_expiry():
    import random

    from gavel.replay.recorded import TOKEN_TTL_S, _mint_reading

    rng = random.Random(7)
    samples = [1300.1, 1733900000.123456, 0.1 + 300, 1e9 + 1 / 3, 300.0000001]
    samples += [rng.uniform(lo, hi) for lo, hi in ((300, 1e3), (1e3, 1e9), (1e9, 4e9)) for _ in range(2000)]
    for expires_at in samples:
        assert _mint_reading(expires_at) + TOKEN_TTL_S == expires_at


# --- M6 F6: RecordedAdapter reproduces how a run ended inside a model call, keyed on the call, not the step: the
# call of the last recorded context.rendered, unanswered, is the one the run ended in, however many calls its step
# made before it.


def _f6_req(text: str) -> ModelRequest:
    return ModelRequest(system="s", messages=(Message(role="user", text=text),), tools=(), max_tokens=8, seed=None,
                        sampling={})


def _f6_adapter(tmp_path, fin: dict, *, answered: int) -> RecordedAdapter:
    """Two calls in step-1 (a category call, then a single call), the first `answered` of them with a response."""
    log = EventLog.create(tmp_path / "run")
    for i, text in enumerate(("category", "single")):
        log.append(kinds.CONTEXT_RENDERED, {"request_hash": request_hash(_f6_req(text))}, actor="harness",
                   on_behalf_of="u", step_id="step-1")
        if i < answered:
            log.append(kinds.MODEL_RESPONSE, {}, actor="model:m", on_behalf_of="u", step_id="step-1",
                       blobs={"response": log.blobs.put_json(make_response("text").model_dump(mode="json"))})
    log.append(kinds.RUN_FINISHED, {"steps": 1, **fin}, actor="harness", on_behalf_of="u")
    log.close()
    return RecordedAdapter(log.events, log.blobs, load_profile("test-frontier"))


@pytest.mark.parametrize(("fin", "raised"), [
    ({"status": "interrupted"}, KeyboardInterrupt),
    ({"status": "refused"}, ModelRefused),
    ({"status": "errored", "error": "ModelUnavailable: down"}, Exception),
])
async def test_second_call_of_a_step_reproduces_the_outcome(tmp_path, fin, raised):
    a = _f6_adapter(tmp_path, fin, answered=1)
    assert (await a.complete(_f6_req("category"))).text == "text"
    with pytest.raises(raised) as ei:
        await a.complete(_f6_req("single"))
    assert not isinstance(ei.value, ReplayDivergence) and a.divergence is None


async def test_unanswered_last_call_of_a_completed_run_diverges(tmp_path):
    a = _f6_adapter(tmp_path, {"status": "completed"}, answered=1)
    await a.complete(_f6_req("category"))
    with pytest.raises(ReplayDivergence, match=r"^replay diverged at model call 2: expected 'no recorded response'"):
        await a.complete(_f6_req("single"))


async def test_unanswered_call_with_a_later_call_diverges(tmp_path):
    a = _f6_adapter(tmp_path, {"status": "interrupted"}, answered=0)
    with pytest.raises(ReplayDivergence):  # a later call was recorded, so the run did not end in this one
        await a.complete(_f6_req("category"))

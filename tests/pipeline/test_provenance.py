"""M3a Task 7: transport results carry an outcome; every tool result says where it came from (3.2, 6.8)."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from pydantic import ValidationError

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.ports import ToolResult
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Deny, Hook, Kind, Principal, ToolOutcome, TransportResult, result_text
from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import LocalToolTransport
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import TOOLS, local_registry
from gavel.tools.manifest import ToolManifest

FNS = {name: fn for name, (_, fn) in TOOLS.items()}
PRINCIPAL = Principal(user="user:t", host="h", elevation="standard", session_id="s")
REGISTRY = {"make": local_registry}  # tests swap the factory to change the toy tool's manifest


def destructive_toy(monkeypatch):
    """Make word_count destructive for the live run and for replay_exact (which builds its own registry)."""

    def factory(servers=(), artifacts=False):
        registry = local_registry(servers, artifacts=artifacts)
        registry.manifests[("toy", "word_count")] = ToolManifest(
            tool="word_count", server="toy", risk="destructive", model_visible=True, category="text"
        )
        return registry

    monkeypatch.setitem(REGISTRY, "make", factory)
    monkeypatch.setattr("gavel.replay.exact.local_registry", factory)


@pytest.fixture
def profile():
    return load_profile("test-frontier")


def wc(i, text):
    return ToolCallReq(id=f"c{i}", name="word_count", args={"text": text}, raw_args=None, parse_error=None)


class DenyAll:
    id = "deny_all"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 50
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    async def evaluate(self, ctx):
        return Deny("nope")


class EscalateAll(DenyAll):
    id = "escalate_all"

    async def evaluate(self, ctx):
        from gavel.intercept.contract import Escalate

        return Escalate("check")


def run_loop(tmp_path, profile, script, *, extra=(), approvals=(), transport=None, run_id="RUN1", clock=None):
    log = EventLog.create(tmp_path / run_id, run_id)
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = REGISTRY["make"]()
    ex = InProcessChangeExecutor(registry)
    p = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *extra],
        log,
        PRINCIPAL,
        ScriptedApprovalPort(list(approvals)),
        tools=FNS,
        transport=transport,
        registry=registry,
        adapter=FakeAdapter(profile, script),
        **({"clock": clock} if clock is not None else {}),
        executor=ex,
    )
    result = asyncio.run(
        run(
            "count", profile=profile, port=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "test-frontier"},
        )
    )
    log.close()
    return result, log


def of(log, kind):
    return [e for e in log.events if e.kind == kind]


def test_dispatched_result_parent_is_tool_dispatched(tmp_path, profile):
    script = [make_response(tool_calls=[wc(1, "a b c")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script)
    assert result.status == "completed"
    [d] = of(log, kinds.TOOL_DISPATCHED)
    [r] = of(log, kinds.TOOL_RESULT)
    assert d.payload["purpose"] == "model_call"
    assert d.payload["server"] == "toy"  # final review M2: as a harness read's tool.dispatched names it
    assert r.parent_seq == d.seq
    assert r.actor == "server:toy"
    assert r.payload["origin"] == "dispatched"
    assert r.payload["purpose"] == "model_call"
    assert r.payload["transport_outcome"] == "returned"
    assert r.payload["text"] == '{"words": 3}'
    assert r.approval_id is None


def test_approved_result_carries_approval_id(tmp_path, profile, monkeypatch):
    destructive_toy(monkeypatch)
    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script, approvals=[ApprovalDecision("approve", "human:a"),
                                                                ApprovalDecision("reject", "human:a")])
    # The destructive call has no settle spec: no finding, its entry stays open and 6.7 plans unknown for it
    # (ledger_escalate), so the run halts for the human (Task 13a fix round 1).
    assert result.status == "halted" and log.events[-1].payload["reason"] == "escalated:word_count:unknown"
    resolved, post = of(log, kinds.APPROVAL_RESOLVED)  # the approval, then [h]alt on the post-execution card
    assert post.payload["action"] == "reject" and "token" not in post.payload
    [d] = of(log, kinds.TOOL_DISPATCHED)
    [r] = of(log, kinds.TOOL_RESULT)
    approval_id = resolved.payload["approval_id"]
    assert d.approval_id == approval_id
    assert r.approval_id == approval_id
    assert r.parent_seq == d.seq and r.payload["origin"] == "dispatched"


def test_denied_result_origin_harness(tmp_path, profile):
    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script, extra=[DenyAll()])
    assert result.status == "completed"
    assert of(log, kinds.TOOL_DISPATCHED) == []
    [prop] = of(log, kinds.TOOL_PROPOSED)
    [r] = of(log, kinds.TOOL_RESULT)
    assert r.payload["origin"] == "harness"
    assert r.payload["purpose"] == "model_call"
    assert r.payload["transport_outcome"] is None
    assert r.actor == "harness"
    assert r.parent_seq == prop.seq
    assert r.approval_id is None


def test_concurrent_distinct_reads_attributed_by_ticket(tmp_path, profile):
    finished: list[str] = []

    class ReverseTransport:
        """The first call waits for the second, so they complete in reverse order."""

        def __init__(self):
            self.second_done = asyncio.Event()
            self.started = 0

        async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
            self.started += 1
            if self.started == 1:
                await self.second_done.wait()
            finished.append(args["text"])
            if self.started == 2 and not self.second_done.is_set():
                self.second_done.set()
            return TransportResult(json.dumps({"echo": args["text"]}), False, {})

    script = [make_response(tool_calls=[wc(1, "first"), wc(2, "second")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script, transport=ReverseTransport())
    assert result.status == "completed"
    assert finished == ["second", "first"]
    dispatched = {e.payload["args_hash"]: e.seq for e in of(log, kinds.TOOL_DISPATCHED)}
    assert len(dispatched) == 2
    by_call = {e.payload["call_id"]: e for e in of(log, kinds.TOOL_RESULT)}
    for call_id, text in (("c1", "first"), ("c2", "second")):
        r = by_call[call_id]
        assert r.parent_seq == dispatched[sha256_hex({"text": text})]
        assert json.loads(r.payload["text"]) == {"echo": text}
        assert r.payload["origin"] == "dispatched"


def test_duplicate_call_shares_first_dispatched_seq(tmp_path, profile):
    script = [make_response(tool_calls=[wc(1, "a b"), wc(2, "a b")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script)
    assert result.status == "completed"
    [d] = of(log, kinds.TOOL_DISPATCHED)
    results = of(log, kinds.TOOL_RESULT)
    assert [r.payload["call_id"] for r in results] == ["c1", "c2"]
    assert all(r.parent_seq == d.seq and r.payload["origin"] == "dispatched" for r in results)

    # The same at the ToolResult level: both carry the first call's dispatched_seq.
    log2 = EventLog.create(tmp_path / "b")
    p = Pipeline([], log2, PRINCIPAL, None, tools=FNS, registry=local_registry())
    out = asyncio.run(p.tool_batch([wc(1, "x"), wc(2, "x")], step_id="st"))
    [d2] = of(log2, kinds.TOOL_DISPATCHED)
    assert [r.dispatched_seq for r in out] == [d2.seq, d2.seq]
    assert [r.call_id for r in out] == ["c1", "c2"]


def test_replay_text_exact_without_redump(tmp_path):
    """The RecordedTransport serves the recorded text byte for byte; the real Dispatcher logs the dispatch."""
    cases = [("step-1", "c1", "a", '{"a":   1}', False), ("step-2", "c2", "b", "tool exploded", True)]
    for step, call_id, text, result, is_error in cases:
        rec = EventLog.create(tmp_path / f"rec-{call_id}")
        d = rec.append(
            kinds.TOOL_DISPATCHED,
            {"tool": "word_count", "args_hash": sha256_hex({"text": text}), "ticket_id": "t", "purpose": "model_call",
             "server": "toy", "call_id": call_id},
            actor="harness", on_behalf_of="u", step_id=step,
        )
        rec.append(
            kinds.TOOL_RESULT,
            {"call_id": call_id, "name": "word_count", "text": result, "is_error": is_error,
             "origin": "dispatched", "purpose": "model_call", "transport_outcome": "returned"},
            actor="server:toy", on_behalf_of="u", step_id=step, parent_seq=d.seq,
        )
        log = EventLog.create(tmp_path / f"out-{call_id}")
        p = Pipeline([], log, PRINCIPAL, None, "replay", registry=local_registry(), recorded=rec.events,
                     recorded_blobs=rec.blobs)
        [res] = asyncio.run(p.tool_batch([wc(call_id[1:], text)], step_id=step))
        assert (res.text, res.is_error) == (result, is_error)
        assert res.origin == "dispatched" and res.transport_outcome == "returned"
        assert res.actor == "server:toy"
        assert res.dispatched_seq == log.events[-1].seq == d.seq
        assert log.events[-1].kind == kinds.TOOL_DISPATCHED and p.replay_divergence is None


def test_replay_dispatch_refusal_equal(tmp_path, profile, monkeypatch):
    """The Dispatcher refuses an approved call whose token expired before dispatch; in replay the real
    Dispatcher, on the recorded clock readings, refuses it again, so the tool.result (origin harness, parent
    tool.proposed) is equal."""
    destructive_toy(monkeypatch)
    ticks = iter([0.0])

    def clock():  # the token is minted at 0 and checked long after its 300 s expiry
        return next(ticks, 10_000.0)

    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    result, log = run_loop(
        tmp_path, profile, script, approvals=[ApprovalDecision("approve", "human:a")], clock=clock
    )
    assert result.status == "completed"
    assert of(log, kinds.TOOL_DISPATCHED) == []
    [prop] = of(log, kinds.TOOL_PROPOSED)
    [r] = of(log, kinds.TOOL_RESULT)
    assert r.payload["text"] == "error: approval_expired"
    assert r.payload["origin"] == "harness" and r.actor == "harness" and r.parent_seq == prop.seq
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal is True, report.first_diff


def _deep(n):
    d: dict = {}
    for _ in range(n):
        d = {"a": d}
    return d


def test_local_transport_deep_result_is_error():
    t = LocalToolTransport({"deep": lambda a: _deep(10_000)})
    tr = asyncio.run(t.call("toy", "deep", {}, dispatched_seq=0))
    assert tr == TransportResult("error: result not serialisable: RecursionError", True, {})
    assert tr.outcome == "returned"


def test_local_transport_raising_tool_keeps_text():
    def boom(args):
        raise RuntimeError("tool broke")

    t = LocalToolTransport({"boom": boom})
    tr = asyncio.run(t.call("toy", "boom", {}, dispatched_seq=0))
    assert (tr.text, tr.is_error, tr.raw, tr.outcome) == ("error: RuntimeError: tool broke", True, {}, "returned")


def test_result_text_rules():
    assert result_text({"é": 1}) == TransportResult('{"é": 1}', False, {"é": 1})
    assert result_text({1, 2}).text == "error: result not serialisable: TypeError"
    assert result_text({"x": object()}) == TransportResult("error: result not serialisable: TypeError", True, {})


def test_transport_answering_without_a_transport_result_is_an_error(tmp_path):
    class DictTransport:
        async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
            return {"words": 1}

    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, transport=DictTransport(), registry=local_registry())
    [res] = asyncio.run(p.tool_batch([wc(1, "a")], step_id="st"))
    assert (res.text, res.is_error) == ("error: invalid transport result: dict", True)
    assert (res.origin, res.transport_outcome) == ("dispatched", "protocol_error")


# --- fix round 1 (R11) ---------------------------------------------------------------------------


class PostWrap:
    """An enforce wrap that runs the call, then answers with body(out)."""

    kind = Kind.WRAP
    version = "1"
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 50
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, body, *, call=True):
        self.id = id
        self.body = body
        self.call = call

    async def around(self, ctx, call_next):
        out = await call_next(ctx) if self.call else None
        return self.body(out)


def _redact_error(out):
    return ToolOutcome(status="error", error="redacted")


def _replace_transport(out):
    return dataclasses.replace(out, transport=TransportResult("REDACTED", False, {}))


def test_post_dispatch_error_outcome_replays_equal(tmp_path, profile):
    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script, extra=[PostWrap("redact", _redact_error)])
    assert result.status == "completed"
    [r] = of(log, kinds.TOOL_RESULT)
    assert (r.payload["origin"], r.payload["transport_outcome"], r.payload["text"]) == (
        "substituted", None, "error: redacted"
    )
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[PostWrap("redact", _redact_error)])
    assert report.equal is True, report.first_diff


def test_wrap_replacing_transport_is_substituted_and_replays_equal(tmp_path, profile):
    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    result, log = run_loop(tmp_path, profile, script, extra=[PostWrap("swap", _replace_transport)])
    assert result.status == "completed"
    [d] = of(log, kinds.TOOL_DISPATCHED)
    [r] = of(log, kinds.TOOL_RESULT)
    assert (r.payload["origin"], r.actor, r.payload["text"]) == ("substituted", "harness", "REDACTED")
    assert r.parent_seq == d.seq  # the real dispatched_seq is kept: it matches what the Dispatcher wrote
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[PostWrap("swap", _replace_transport)])
    assert report.equal is True, report.first_diff


def test_wrap_forging_dispatched_seq_is_substituted(tmp_path):
    def forge(out):
        return ToolOutcome(status="unknown", transport=TransportResult("fake", False, {}), dispatched_seq=0)

    log = EventLog.create(tmp_path / "run")
    p = Pipeline([PostWrap("forge", forge, call=False)], log, PRINCIPAL, None, tools=FNS, registry=local_registry())
    [res] = asyncio.run(p.tool_batch([wc(1, "a")], step_id="st"))
    assert of(log, kinds.TOOL_DISPATCHED) == []
    assert (res.origin, res.dispatched_seq, res.server, res.actor) == ("substituted", None, None, "harness")


def test_refused_result_has_no_approval_id(tmp_path, profile, monkeypatch):
    destructive_toy(monkeypatch)
    ticks = iter([0.0])
    script = [make_response(tool_calls=[wc(1, "a b")]), make_response("done")]
    _, log = run_loop(
        tmp_path, profile, script, approvals=[ApprovalDecision("approve", "human:a")],
        clock=lambda: next(ticks, 10_000.0),
    )
    [r] = of(log, kinds.TOOL_RESULT)
    assert r.payload["text"] == "error: approval_expired"
    assert r.approval_id is None


def test_tool_result_transport_outcome_is_typed():
    with pytest.raises(ValidationError):
        ToolResult(call_id="c", name="n", text="t", is_error=False, origin="harness", transport_outcome="bogus")

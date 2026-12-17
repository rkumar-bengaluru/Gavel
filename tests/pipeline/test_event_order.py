"""M3b Task 3 (owner decision 3): per-call events written after I/O in a concurrent read batch are buffered per
call and flushed in model order, so exact replay stays strict; tool.dispatched is never buffered; a list change
heard during a wrap's own I/O is refused innermost, immediately before the Dispatcher."""

from __future__ import annotations

import asyncio

from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.core.loop import run
from gavel.intercept import eventbuf
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal, result_text
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import local_registry

PRINCIPAL = Principal(user="user:t", host="h", elevation="standard", session_id="s")
SPIN = 10_000  # bound on every cooperative wait below: a test fails, it never hangs


class _Wrap:
    kind = Kind.WRAP
    version = "1"
    priority = 50
    on_error = "deny"
    timeout_s = 5.0
    hooks = frozenset({Hook.WRAP_TOOL})

    def __init__(self, id, fn, *, mode="enforce"):
        self.id = id
        self.fn = fn
        self.mode = mode

    async def around(self, ctx, call_next):
        return await self.fn(ctx, call_next)


async def _passthrough(ctx, call_next):
    return await call_next(ctx)


def _shadow():
    """A shadow pass-through wrap: it logs decision.made{Allow} after the inner call returned."""
    return _Wrap("spy", _passthrough, mode="shadow")


async def _spin(pred):
    for _ in range(SPIN):
        if pred():
            return
        await asyncio.sleep(0)
    raise AssertionError("cooperative wait never satisfied")


class OrderedTransport:
    """Every call waits until all `n` calls have started, then completes in `order` (indexes of arrival)."""

    def __init__(self, n, order, check=None):
        self.n = n
        self.order = list(order)
        self.check = check
        self.started: list[str] = []
        self.done: list[str] = []
        self.buffers: list[eventbuf.CallBuffer | None] = []
        self.armed: list[bool] = []  # the call's buffer was armed when the send reached the transport

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        if self.check is not None:
            self.check(dispatched_seq)
        buf = eventbuf.current()
        self.buffers.append(buf)
        self.armed.append(buf is not None and buf.armed)
        me = len(self.started)
        self.started.append(args["text"])
        await _spin(lambda: len(self.started) >= self.n)
        rank = self.order.index(me)
        await _spin(lambda: len(self.done) >= rank)
        self.done.append(args["text"])
        return result_text({"words": len(args["text"].split())})


def _calls(n):
    words = ["a", "a b", "a b c", "a b c d"]
    return [ToolCallReq(id=f"c{i + 1}", name="word_count", args={"text": words[i]}, raw_args=None, parse_error=None)
            for i in range(n)]


def _record(run_dir, calls, transport, interceptors=()):
    profile = load_profile("test-frontier")
    log = EventLog.create(run_dir, run_dir.name)
    adapter = FakeAdapter(profile, [make_response(tool_calls=calls), make_response("done")])
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = local_registry()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *interceptors], log, PRINCIPAL, ScriptedApprovalPort([]),
        transport=transport, registry=registry, adapter=adapter,
        executor=ex,
    )
    result = asyncio.run(run("count", profile=profile, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier"}, budgets=budgets, budget_state=state))
    log.close()
    assert result.status == "completed"
    return log


def _signature(events):
    return [(e.kind, e.payload.get("call_id"), e.payload.get("interceptor")) for e in events]


def test_post_io_events_flushed_in_model_order(tmp_path):
    sigs = []
    for name, order in (("RUN1", [1, 0]), ("RUN2", [0, 1])):  # RUN1: call 2 completes before call 1
        t = OrderedTransport(2, order)
        log = _record(tmp_path / name, _calls(2), t, [_shadow()])
        assert t.done == (["a b", "a"] if name == "RUN1" else ["a", "a b"])
        spy = [e.payload["call_id"] for e in log.events
               if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "spy@1"]
        assert spy == ["c1", "c2"]  # call 1's shadow decision.made precedes call 2's
        sigs.append(_signature(log.events))
        report = replay_exact(tmp_path / name, tmp_path / f"{name}-replay", extra_interceptors=[_shadow()])
        assert report.equal, report.first_diff
    assert sigs[0] == sigs[1]


def test_tool_dispatched_never_buffered(tmp_path):
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    synced: list[int] = []
    real_sync = log.sync

    def sync():
        synced.append(len(log.events))
        real_sync()

    log.sync = sync
    seen = []

    def check(seq):
        e = log.events[seq]
        seen.append(seq)
        assert e.kind == kinds.TOOL_DISPATCHED and e.seq == seq
        assert any(n > seq for n in synced), "tool.dispatched not synced before the send"

    t = OrderedTransport(2, [1, 0], check)
    registry = local_registry()
    budgets, state = Budgets(tokens=10**6), BudgetState()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline([*required_interceptors(registry, budgets, state, ex), _shadow()], log, PRINCIPAL,
                        ScriptedApprovalPort([]), transport=t, registry=registry, executor=ex)
    results = asyncio.run(pipeline.tool_batch(_calls(2), step_id="step-1"))
    assert [r.origin for r in results] == ["dispatched", "dispatched"]
    assert len(seen) == 2
    assert t.armed == [True, True]  # read batch: each call's buffer armed by its own tool.dispatched
    assert t.buffers[0] is not t.buffers[1]


def test_sequential_batch_unbuffered(tmp_path):
    """A parse error makes the batch sequential: each call's events are written as they happen, unbuffered."""
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    t = _SeqTransport()
    registry = local_registry()
    budgets, state = Budgets(tokens=10**6), BudgetState()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline([*required_interceptors(registry, budgets, state, ex), _shadow()], log, PRINCIPAL,
                        ScriptedApprovalPort([]), transport=t, registry=registry, executor=ex)
    bad = ToolCallReq(id="c0", name="word_count", args=None, raw_args="{", parse_error="bad json")
    results = asyncio.run(pipeline.tool_batch([bad, *_calls(2)], step_id="step-1"))
    assert [r.call_id for r in results] == ["c0", "c1", "c2"]
    assert t.buffers == [None, None]  # a sequential batch never sets a buffer
    kinds_seen = [(e.kind, e.payload.get("call_id")) for e in log.events
                  if e.kind == kinds.TOOL_DISPATCHED or e.payload.get("interceptor") == "spy@1"]
    assert kinds_seen == [(kinds.TOOL_DISPATCHED, "c1"), (kinds.DECISION_MADE, "c1"),
                          (kinds.TOOL_DISPATCHED, "c2"), (kinds.DECISION_MADE, "c2")]


class _SeqTransport:
    def __init__(self):
        self.buffers = []

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        self.buffers.append(eventbuf.current())
        await asyncio.sleep(0)
        return result_text({"words": len(args["text"].split())})


def test_tool_dispatched_order_is_model_order_for_reads(tmp_path):
    t = OrderedTransport(3, [2, 1, 0])  # reverse completion
    log = _record(tmp_path / "RUN1", _calls(3), t, [_shadow()])
    assert t.done == ["a b c", "a b", "a"]

    def dispatched(events):
        return [(e.seq, e.payload["call_id"]) for e in events
                if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("purpose") == "model_call"]

    live = dispatched(log.events)
    assert [c for _, c in live] == ["c1", "c2", "c3"]
    assert [s for s, _ in live] == sorted(s for s, _ in live)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[_shadow()])
    assert report.equal, report.first_diff
    replayed, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert dispatched(replayed) == live


def test_list_changed_during_wrap_io_refused(tmp_path):
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    t = _SeqTransport()
    registry = local_registry()
    budgets, state = Budgets(tokens=10**6), BudgetState()
    box = {}

    async def marks_then_continues(ctx, call_next):
        box["p"].tool_lists.mark("toy")  # list_changed heard during the wrap's own I/O
        await asyncio.sleep(0)
        return await call_next(ctx)

    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline([*required_interceptors(registry, budgets, state, ex), _Wrap("io", marks_then_continues)],
                        log, PRINCIPAL, ScriptedApprovalPort([]), transport=t, registry=registry, executor=ex)
    box["p"] = pipeline
    [res] = asyncio.run(pipeline.tool_batch(_calls(1), step_id="step-1"))
    assert t.buffers == []  # nothing sent
    assert res.text == "error: tool_list_changed" and res.is_error and res.origin == "harness"
    assert not [e for e in log.events if e.kind == kinds.TOOL_DISPATCHED]
    [d] = [e.payload for e in log.events
           if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "tool_list@1"]
    assert d["reason"] == "tool_list_changed" and d["call_id"] == "c1" and d["effective"] == "Deny"

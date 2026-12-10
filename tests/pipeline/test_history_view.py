"""Task 1: interceptors get a read-only history view; ReplayWrap re-records through the pipeline (4.3)."""

from __future__ import annotations

from gavel.core import kinds
from gavel.core.events import EventLog
from gavel.intercept.builtin.replay import ReplayWrap
from gavel.intercept.contract import Hook, Kind, Principal, ToolCall
from gavel.intercept.history import HistoryView
from gavel.intercept.pipeline import Pipeline
from gavel.tools import local_registry

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


class Gate:
    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 10
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, fn):
        self.id = "poke"
        self._fn = fn

    async def evaluate(self, ctx):
        return self._fn(ctx)


class Obs:
    kind = Kind.OBSERVER
    version = "1"
    hooks = frozenset()
    priority = 0
    mode = "enforce"
    on_error = "continue"
    timeout_s = 1.0
    id = "obs"

    def __init__(self):
        self.seen = []

    async def on_event(self, event):
        self.seen.append(event.kind)


def test_history_view_surface(tmp_path):
    log = EventLog.create(tmp_path / "run")
    view = HistoryView(log, log.blobs)
    for name in ("append", "sync", "close", "events", "log"):
        assert not hasattr(view, name)


async def test_history_has_no_write_path(tmp_path):
    log = EventLog.create(tmp_path / "run")

    def poke(ctx):
        ctx.history.append("run.started", {}, actor="x", on_behalf_of="y")

    p = Pipeline([Gate(poke)], log, PRINCIPAL, None)
    before = len(log.events)
    ctx = p._tool_ctx("step-1")
    assert not hasattr(ctx.history, "append")
    assert not hasattr(ctx.history, "sync")
    assert not hasattr(ctx.history, "close")
    res = await p.run_gates(Hook.PRE_TOOL_CALL, ctx)
    assert res.verdict.reason == "host_error:AttributeError"
    assert len(log.events) == before + 1
    assert log.events[-1].kind == kinds.DECISION_MADE


async def test_history_reflects_new_events(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None)
    view = p._tool_ctx(None).history
    assert len(view) == 0
    await p.append(kinds.INPUT_RECEIVED, {"text": "hi"})
    assert len(view) == 1
    assert view[-1].kind == kinds.INPUT_RECEIVED
    assert [e.kind for e in view] == [kinds.INPUT_RECEIVED]
    sha = log.blobs.put(b"abc")
    assert view.blob(sha) == b"abc"


async def test_replay_rerecord_goes_through_pipeline_append(tmp_path):
    rec_log = EventLog.create(tmp_path / "rec")
    manifest = local_registry().manifest(("toy", "word_count"))
    args = {"text": "a"}
    from gavel.core.canon import sha256_hex

    rec_log.append(
        kinds.TOOL_DISPATCHED,
        {"tool": "word_count", "args_hash": sha256_hex(args)},
        actor="dispatcher", on_behalf_of="u", step_id="step-1",
    )
    rec_log.append(
        kinds.TOOL_RESULT,
        {"call_id": "c1", "text": '{"words": 1}', "is_error": False},
        actor="dispatcher", on_behalf_of="u", step_id="step-1",
    )
    wrap = ReplayWrap(rec_log.events, rec_log.blobs)
    obs = Obs()
    log = EventLog.create(tmp_path / "out")
    p = Pipeline([obs, wrap], log, PRINCIPAL, None, "replay")
    assert wrap._rerecord is not None
    call = ToolCall(
        id="c1", server=manifest.server, name="word_count", args=args,
        args_hash=sha256_hex(args), manifest=manifest,
    )
    ctx = p._ctx(Hook.WRAP_TOOL, "step-1", tool=call)
    out = await wrap.around(ctx, None)
    assert out.transport.text == '{"words": 1}' and out.dispatched_seq == log.events[0].seq
    assert kinds.TOOL_DISPATCHED in obs.seen
    assert [e.kind for e in log.events] == [kinds.TOOL_DISPATCHED]
    assert log.events[0].mode == "replay"
    assert log.events[0].actor == "dispatcher"

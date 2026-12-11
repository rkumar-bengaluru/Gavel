"""Task 1: interceptors get a read-only history view; server-actor events go through the pipeline (4.3)."""

from __future__ import annotations

from gavel.core import kinds
from gavel.core.events import EventLog
from gavel.intercept.contract import Hook, Kind, Principal
from gavel.intercept.history import HistoryView
from gavel.intercept.pipeline import Pipeline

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


async def test_append_has_no_actor_overrides_and_append_as_is_server_only(tmp_path):
    """Task 2b (C2): append writes harness events only; _append_as writes server-actor events, through the
    same observers, always on behalf of the principal and in the run's mode."""
    import pytest

    obs = Obs()
    log = EventLog.create(tmp_path / "out")
    p = Pipeline([obs], log, PRINCIPAL, None, "replay")
    for kw in ({"actor": "x"}, {"on_behalf_of": "y"}, {"mode": "live"}):
        with pytest.raises(TypeError):
            await p.append(kinds.INPUT_RECEIVED, {"text": "x"}, **kw)
    with pytest.raises(ValueError):
        await p._append_as(kinds.TOOL_RESULT, {}, actor="harness")
    ev = await p._append_as(kinds.TOOL_RESULT, {"purpose": "harness_read"}, actor="server:toy", parent_seq=None)
    assert (ev.actor, ev.on_behalf_of, ev.mode) == ("server:toy", "u", "replay")
    assert kinds.TOOL_RESULT in obs.seen
    ev = await p.append(kinds.INPUT_RECEIVED, {"text": "x"})
    assert (ev.actor, ev.on_behalf_of, ev.mode) == ("harness", "u", "replay")


async def test_append_as_rejects_on_behalf_of_and_mode_overrides(tmp_path):
    """Task 3 review: _append_as is the Dispatcher's general writer; no caller overrides the principal or mode."""
    import pytest

    log = EventLog.create(tmp_path / "out")
    p = Pipeline([], log, PRINCIPAL, None, "replay")
    for actor in (None, "server:toy"):
        for kw in ({"on_behalf_of": "y"}, {"mode": "live"}):
            with pytest.raises(TypeError):
                await p._append_as(kinds.TOOL_RESULT, {}, actor=actor, **kw)
    assert log.events == []

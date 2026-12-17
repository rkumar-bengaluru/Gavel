"""M3a Task 5: shadow-mode wraps are computed and logged but never applied; a raising wrap denies (4.5, 4.9)."""

from __future__ import annotations

import json

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response, registry_of

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.ports import PipelineHalted
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal, Substitute, ToolOutcome, result_text
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import Message, ModelRefused, ModelRequest, ModelUnavailable, ToolCallReq
from gavel.models.cache import ModelCache
from gavel.models.profiles import load_profile, profile_hash
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
MANIFESTS = {"r1": ToolManifest(tool="r1", server="s", risk="read", model_visible=True, category="c")}


class RecordingTransport:
    def __init__(self):
        self.calls = []

    async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
        self.calls.append((server, name, args))
        return result_text({"ok": name, "args": args})


class W:
    """A configurable wrap for both wrap hooks; `body(ctx, call_next)` is its around()."""

    kind = Kind.WRAP
    version = "1"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, body, *, mode="enforce", priority=50, hooks=(Hook.WRAP_TOOL,)):
        self.id = id
        self.body = body
        self.mode = mode
        self.priority = priority
        self.hooks = frozenset(hooks)
        self.seen = []

    async def around(self, ctx, call_next):
        self.seen.append(ctx)
        return await self.body(ctx, call_next)


def make(tmp_path, interceptors, adapter=None):
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline(
        list(interceptors), log, PRINCIPAL, ScriptedApprovalPort([]),
        transport=t, registry=registry_of(MANIFESTS), adapter=adapter,
    )
    return p, log, t


async def one_call(p, **args):
    [res] = await p.tool_batch([ToolCallReq(id="c1", name="r1", args=args or {"x": 1})], step_id="st")
    return res


def wrap_decisions(log):
    return [
        e for e in log.events
        if e.kind == "decision.made" and e.payload["hook"] in (Hook.WRAP_TOOL.value, Hook.WRAP_MODEL.value)
    ]


def dispatched(log):
    return [e for e in log.events if e.kind == "tool.dispatched"]


TRANSPORT_TEXT = json.dumps({"ok": "r1", "args": {"x": 1}})


# --- shadow --------------------------------------------------------------------------------


async def test_shadow_wrap_substitute_not_applied(tmp_path):
    async def body(ctx, call_next):
        out = await call_next(ctx)
        assert out.transport.raw == {"ok": "r1", "args": {"x": 1}} and out.dispatched_seq is not None
        return Substitute({"fake": True}, "would_replace")

    p, log, t = make(tmp_path, [W("sub", body, mode="shadow")])
    res = await one_call(p)
    assert len(t.calls) == 1
    assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)
    [d] = wrap_decisions(log)
    assert d.payload["interceptor"] == "sub@1"
    assert d.payload["hook"] == "gavel.wrap_tool"
    assert (d.payload["mode"], d.payload["verdict"], d.payload["effective"]) == ("shadow", "Substitute", "Allow")
    assert d.payload["reason"] == "would_replace"
    assert d.payload["tool"] == "r1"


async def test_shadow_wrap_error_result_logged_as_deny(tmp_path):
    async def body(ctx, call_next):
        await call_next(ctx)
        return ToolOutcome(status="error", error="verify_failed")

    p, log, t = make(tmp_path, [W("err", body, mode="shadow")])
    res = await one_call(p)
    assert len(t.calls) == 1 and (res.text, res.is_error) == (TRANSPORT_TEXT, False)
    [d] = wrap_decisions(log)
    assert (d.payload["mode"], d.payload["verdict"], d.payload["effective"]) == ("shadow", "Deny", "Allow")
    assert d.payload["reason"] == "verify_failed"


async def test_shadow_wrap_short_circuit_still_dispatches_once(tmp_path):
    async def substitute(ctx, call_next):
        return Substitute({"cached": True}, "short")

    async def block(ctx, call_next):
        return ToolOutcome(status="not_executed", error="blocked")

    for n, body in enumerate((substitute, block)):
        p, log, t = make(tmp_path / str(n), [W("short", body, mode="shadow")])
        res = await one_call(p)
        assert len(t.calls) == 1
        assert len(dispatched(log)) == 1
        assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)
        [d] = wrap_decisions(log)
        assert (d.payload["mode"], d.payload["effective"]) == ("shadow", "Allow")
        assert d.payload["verdict"] == ("Substitute", "Deny")[n]


async def test_shadow_wrap_raising_does_not_block(tmp_path):
    async def before(ctx, call_next):
        raise ValueError("boom")

    async def after(ctx, call_next):
        await call_next(ctx)
        raise ValueError("boom")

    for n, body in enumerate((before, after)):
        p, log, t = make(tmp_path / str(n), [W("bad", body, mode="shadow")])
        res = await one_call(p)
        assert len(t.calls) == 1
        assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)
        [d] = wrap_decisions(log)
        assert d.payload["verdict"] == "Deny"
        assert d.payload["reason"] == "host_error:ValueError"
        assert (d.payload["mode"], d.payload["effective"]) == ("shadow", "Allow")
        tb = log.blobs.get(d.blobs["traceback"]).decode("utf-8")
        assert "ValueError: boom" in tb


async def test_shadow_wrap_sees_mode_attr(tmp_path):
    async def passthrough(ctx, call_next):
        return await call_next(ctx)

    shadow = W("sh", passthrough, mode="shadow", priority=10)
    enforce = W("en", passthrough, mode="enforce", priority=20)
    p, log, t = make(tmp_path, [shadow, enforce])
    await one_call(p)
    assert [c.attrs["interceptor_mode"] for c in shadow.seen] == ["shadow"]
    assert [c.attrs["interceptor_mode"] for c in enforce.seen] == ["enforce"]
    assert len(t.calls) == 1
    # A pass-through shadow wrap logs its Allow (4.9, as a shadow gate does); the enforce wrap logs nothing.
    [d] = wrap_decisions(log)
    assert d.payload["interceptor"] == "sh@1"
    assert (d.payload["verdict"], d.payload["mode"], d.payload["effective"]) == ("Allow", "shadow", "Allow")


async def test_policy_neutral_shadow_pass_through_logs_nothing(tmp_path):
    async def passthrough(ctx, call_next):
        return await call_next(ctx)

    for wid, logged in (("model_cache", 0), ("replay", 1)):  # Task 2b: "replay" is no longer exempt (D8)
        p, log, t = make(tmp_path / wid, [W(wid, passthrough, mode="shadow")])
        res = await one_call(p)
        assert len(t.calls) == 1 and (res.text, res.is_error) == (TRANSPORT_TEXT, False)
        assert len(wrap_decisions(log)) == logged  # only model_cache, an infrastructure wrap, adds no events


async def test_shadow_wrap_cannot_change_dispatched_args(tmp_path):
    import dataclasses

    async def rewrite(ctx, call_next):
        changed = dataclasses.replace(ctx.tool, args={"x": 999})
        return await call_next(dataclasses.replace(ctx, tool=changed))

    p, _, t = make(tmp_path, [W("rw", rewrite, mode="shadow")])
    res = await one_call(p)
    assert t.calls == [("s", "r1", {"x": 1})]
    assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)


async def test_shadow_wrap_swallowing_inner_error_does_not_hide_it(tmp_path, profile):
    async def swallow(ctx, call_next):
        try:
            return await call_next(ctx)
        except ModelUnavailable:
            return make_response("invented")

    boom = ModelUnavailable("down")
    adapter = FakeAdapter(profile, [boom])
    p, log, _ = make(tmp_path, [W("sw", swallow, mode="shadow", hooks=(Hook.WRAP_MODEL,))], adapter)
    with pytest.raises(ModelUnavailable) as e:
        await p(request(), step_id="step-1")
    assert e.value is boom
    [d] = wrap_decisions(log)
    assert (d.payload["verdict"], d.payload["mode"], d.payload["effective"]) == ("Substitute", "shadow", "Allow")


# --- call_next is memoised -----------------------------------------------------------------


async def test_call_next_twice_dispatches_once(tmp_path):
    seen = []

    async def twice(ctx, call_next):
        first = await call_next(ctx)
        second = await call_next(ctx)
        seen.append((first, second))
        return second

    p, log, t = make(tmp_path, [W("twice", twice)])
    res = await one_call(p)
    assert len(t.calls) == 1
    assert len(dispatched(log)) == 1
    assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)
    [(first, second)] = seen
    assert first is second
    refusals = [e for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "dispatch@1"]
    assert refusals == []
    assert not any(e.payload.get("reason") == "ticket_reused" for e in log.events if e.kind == "decision.made")


async def test_call_next_twice_reraises_same_exception(tmp_path, profile):
    caught = []

    async def twice(ctx, call_next):
        for _ in range(2):
            try:
                await call_next(ctx)
            except ModelUnavailable as exc:
                caught.append(exc)
        raise caught[0]

    adapter = FakeAdapter(profile, [ModelUnavailable("down")])
    p, _, _ = make(tmp_path, [W("twice", twice, hooks=(Hook.WRAP_MODEL,))], adapter)
    with pytest.raises(ModelUnavailable):
        await p(request(), step_id="step-1")
    assert len(adapter.requests) == 1
    assert len(caught) == 2 and caught[0] is caught[1]


# --- enforce wrap that raises --------------------------------------------------------------


async def test_enforce_wrap_raising_logs_deny_with_traceback(tmp_path, profile):
    async def bad(ctx, call_next):
        raise KeyError("nope")

    p, log, t = make(tmp_path / "tool", [W("bad", bad)])
    res = await one_call(p)
    assert t.calls == []
    assert (res.text, res.is_error) == ("error: host_error:KeyError", True)
    [d] = wrap_decisions(log)
    assert d.payload["interceptor"] == "bad@1"
    assert (d.payload["verdict"], d.payload["reason"]) == ("Deny", "host_error:KeyError")
    assert (d.payload["mode"], d.payload["effective"]) == ("enforce", "Deny")
    assert "KeyError" in log.blobs.get(d.blobs["traceback"]).decode("utf-8")

    adapter = FakeAdapter(profile, [make_response("unused")])
    p, log, _ = make(tmp_path / "model", [W("bad", bad, hooks=(Hook.WRAP_MODEL,))], adapter)
    with pytest.raises(PipelineHalted) as e:
        await p(request(), step_id="step-1")
    assert e.value.reason == "host_error:KeyError"
    assert adapter.requests == []
    [d] = wrap_decisions(log)
    assert (d.payload["hook"], d.payload["reason"], d.payload["effective"]) == (
        "gavel.wrap_model", "host_error:KeyError", "Deny",
    )
    assert "traceback" in d.blobs


async def test_enforce_wrap_raising_its_own_error_after_inner_failure_is_host_error(tmp_path, profile):
    async def rethrow(ctx, call_next):
        try:
            return await call_next(ctx)
        except ModelUnavailable:
            raise RuntimeError("wrapped") from None

    adapter = FakeAdapter(profile, [ModelUnavailable("down")])
    p, _, _ = make(tmp_path, [W("rt", rethrow, hooks=(Hook.WRAP_MODEL,))], adapter)
    with pytest.raises(PipelineHalted) as e:
        await p(request(), step_id="step-1")
    assert e.value.reason == "host_error:RuntimeError"


async def test_wrong_result_type_is_invalid_result(tmp_path, profile):
    async def wrong(ctx, call_next):
        await call_next(ctx)
        return {"not": "an outcome"}

    p, log, _ = make(tmp_path / "tool", [W("wrong", wrong)])
    res = await one_call(p)
    # The wrap failed after the call was dispatched: it is reported as ran, outcome unknown (Task 12b).
    assert (res.text, res.is_error) == (
        "error: host_error:invalid_result (the call was dispatched; its outcome is unknown)", True)
    assert res.origin == "harness" and res.dispatched_seq is not None
    [d] = wrap_decisions(log)
    assert (d.payload["verdict"], d.payload["reason"], d.payload["effective"]) == (
        "Deny", "host_error:invalid_result", "Deny",
    )
    # Final review M4: a read has no receipt, so no 6.7 response is claimed; what the server answered is kept.
    assert res.response is None and res.verification is None
    assert res.transport == {"text": TRANSPORT_TEXT, "is_error": False, "outcome": "returned"}

    async def bad_dump(ctx, call_next):
        return Substitute({"text": 1}, "broken")

    adapter = FakeAdapter(profile, [make_response("unused")])
    result, log = await run_loop(
        tmp_path / "model", profile, [], [W("bad_dump", bad_dump, hooks=(Hook.WRAP_MODEL,))], adapter=adapter
    )
    assert result.status == "halted"
    fin = [e for e in log.events if e.kind == "run.finished"][-1]
    assert fin.payload["reason"] == "host_error:invalid_result"


async def test_cancelled_inner_call_is_not_memoised(tmp_path, profile):
    import asyncio

    outcomes = []

    async def twice(ctx, call_next):
        try:
            await call_next(ctx)
        except asyncio.CancelledError:
            outcomes.append("cancelled")
        try:
            await call_next(ctx)
        except RuntimeError as exc:
            outcomes.append(str(exc))
        return make_response("done")

    adapter = FakeAdapter(profile, [asyncio.CancelledError()])
    p, _, _ = make(tmp_path, [W("twice", twice, hooks=(Hook.WRAP_MODEL,))], adapter)
    resp = await p(request(), step_id="step-1")
    assert resp.text == "done"
    assert outcomes == ["cancelled", "inner chain cancelled"]
    assert len(adapter.requests) == 1


async def test_inner_exception_through_wrap_propagates(tmp_path, profile):
    for n, (exc, status) in enumerate(((ModelRefused("no"), "refused"), (ModelUnavailable("x"), "errored"))):
        cache = ModelCache(tmp_path / f"cache{n}")
        result, log = await run_loop(tmp_path / f"run{n}", profile, [exc], [ModelCacheWrap(cache, profile)])
        assert result.status == status
        assert wrap_decisions(log) == []


async def test_off_wrap_skipped(tmp_path):
    async def body(ctx, call_next):
        raise AssertionError("an off wrap must never run")

    w = W("off", body, mode="off")
    p, log, t = make(tmp_path, [w])
    res = await one_call(p)
    assert w.seen == [] and len(t.calls) == 1
    assert (res.text, res.is_error) == (TRANSPORT_TEXT, False)
    assert wrap_decisions(log) == []


# --- ModelCacheWrap honours mode -----------------------------------------------------------


@pytest.fixture
def profile():
    return load_profile("test-frontier")


def request(text="hi"):
    return ModelRequest(
        system="s", messages=(Message(role="user", text=text),), tools=(), max_tokens=10, seed=1, sampling={},
    )


def cache_key(req, profile):
    return sha256_hex(req.model_dump(mode="json")) + ":" + profile_hash(profile)


async def run_loop(path, profile, script, extra, adapter=None):
    log = EventLog.create(path)
    adapter = adapter or FakeAdapter(profile, script)
    budgets, state = Budgets(tokens=10**9), BudgetState()
    registry = registry_of(MANIFESTS)
    ex = InProcessChangeExecutor(registry)
    p = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *extra], log, PRINCIPAL, ScriptedApprovalPort([]), transport=RecordingTransport(),
        registry=registry, adapter=adapter,
        executor=ex,
    )
    result = await run(
        "count", profile=profile, port=p, log=log, principal="u",
        budgets=budgets, budget_state=state,
    )
    return result, log


async def test_model_cache_shadow_serves_nothing(tmp_path, profile):
    cache = ModelCache(tmp_path / "cache")
    req = request()
    cache.put(cache_key(req, profile), make_response("from cache"))
    adapter = FakeAdapter(profile, [make_response("from model")])
    p, log, _ = make(tmp_path / "hit", [ModelCacheWrap(cache, profile, mode="shadow")], adapter)
    resp = await p(req, step_id="step-1")
    assert resp.text == "from model" and len(adapter.requests) == 1
    [d] = wrap_decisions(log)
    assert d.payload["interceptor"] == "model_cache@1"
    assert (d.payload["verdict"], d.payload["reason"]) == ("Substitute", "cache_hit")
    assert (d.payload["mode"], d.payload["effective"]) == ("shadow", "Allow")

    # A miss in shadow never writes the cache (C4) and logs nothing of its own.
    miss = request("other")
    adapter = FakeAdapter(profile, [make_response("fresh")])
    p, log, _ = make(tmp_path / "miss", [ModelCacheWrap(cache, profile, mode="shadow")], adapter)
    resp = await p(miss, step_id="step-1")
    assert resp.text == "fresh" and len(adapter.requests) == 1
    assert cache.get(cache_key(miss, profile)) is None
    assert wrap_decisions(log) == []


async def test_enforce_substitute_logged(tmp_path):
    async def body(ctx, call_next):
        return Substitute({"fake": True}, "cached")

    p, log, t = make(tmp_path, [W("sub", body)])
    await one_call(p)
    assert t.calls == []
    [d] = wrap_decisions(log)
    assert d.payload["interceptor"] == "sub@1"
    assert (d.payload["verdict"], d.payload["mode"], d.payload["effective"]) == ("Substitute", "enforce", "Substitute")
    assert d.payload["reason"] == "cached"


async def test_enforce_annotation_not_logged_as_substitute(tmp_path):
    async def body(ctx, call_next):
        out = await call_next(ctx)
        return ToolOutcome(status="verified", transport=out.transport, dispatched_seq=out.dispatched_seq)

    p, log, t = make(tmp_path, [W("note", body)])
    await one_call(p)
    assert len(t.calls) == 1
    assert wrap_decisions(log) == []


async def test_enforce_model_cache_hit_logs_nothing(tmp_path, profile):
    cache = ModelCache(tmp_path / "cache")
    req = request()
    cache.put(cache_key(req, profile), make_response("from cache"))
    adapter = FakeAdapter(profile, [make_response("from model")])
    p, log, _ = make(tmp_path / "hit", [ModelCacheWrap(cache, profile, mode="enforce")], adapter)
    resp = await p(req, step_id="step-1")
    assert resp.text == "from cache" and adapter.requests == []
    assert wrap_decisions(log) == []

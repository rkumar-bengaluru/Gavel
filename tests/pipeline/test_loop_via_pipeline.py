"""Task 22: the loop runs through the interceptor Pipeline (design 9.1, 11.1)."""

from __future__ import annotations

import json

import pytest
from conftest import DirectModelCaller, DirectToolRunner, FakeAdapter, ScriptedApprovalPort, make_response

from gavel.approval.port import ApprovalDecision
from gavel.cli.main import main
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.core.ports import Lifecycle
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.builtin.replay import ReplayWrap
from gavel.intercept.bundle import REQUIRED_BUNDLE_M2, required_interceptors
from gavel.intercept.contract import Deny, Halt, Hook, Kind, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ModelRefused, ModelUnavailable, ToolCallReq
from gavel.models.cache import ModelCache
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import MANIFESTS, TOOLS, toy

SPECS = [spec for spec, _ in TOOLS.values()]
FNS = {name: fn for name, (_, fn) in TOOLS.items()}


@pytest.fixture
def profile():
    return load_profile("qwen3-8b")


def call(i, name="word_count", args=None, parse_error=None):
    return ToolCallReq(
        id=f"c{i}",
        name=name,
        args=args,
        raw_args=None if args is not None else "{bad",
        parse_error=parse_error,
    )


def make_pipeline(log, adapter, budgets, state, *, extra=(), port=None, principal="tester", manifests=MANIFESTS):
    return Pipeline(
        [*required_interceptors(manifests, SPECS, budgets, state), *extra],
        log,
        Principal(user=principal, host="h", elevation="standard", session_id="s"),
        port or ScriptedApprovalPort([]),
        tools=FNS,
        manifests=manifests,
        specs=SPECS,
        adapter=adapter,
    )


async def go(tmp_path, profile, script, variant, budgets=None, extra=()):
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, script)
    if variant == "direct":
        model = DirectModelCaller(adapter, log)
        tools = DirectToolRunner({"word_count": (toy.WORD_COUNT, toy.word_count)}, log)
        state = None
    else:
        state = BudgetState()
        b = budgets or Budgets(tokens=profile.token_budget)
        model = tools = make_pipeline(log, adapter, b, state, extra=extra)
    result = await run(
        "count",
        profile=profile,
        model=model,
        tools=tools,
        log=log,
        principal="tester",
        budgets=budgets,
        budget_state=state,
    )
    return result, log, adapter


def check_log(log):
    rep = verify_log(log.run_dir / "events.jsonl")
    assert rep.status == "intact"
    assert rep.sealed


def kinds(log):
    return [e.kind for e in log.events]


# --- the Task 13 loop test bodies, run over both port implementations ----------------------

UNKNOWN_TOOL_TEXT = {
    "direct": "unknown tool 'format_disk'",
    "pipeline": "Tool 'format_disk' is not available",
}


async def _completes_on_no_tool_call(tmp_path, profile, variant):
    script = [
        make_response(tool_calls=[call(1, args={"text": "a b c"})]),
        make_response(text="3 words"),
    ]
    result, log, adapter = await go(tmp_path, profile, script, variant)
    assert result.status == "completed"
    assert result.final_text == "3 words"
    assert result.steps == 2
    tool_msgs = [m for m in adapter.requests[1].messages if m.role == "tool"]
    assert json.loads(tool_msgs[0].text) == {"words": 3}
    res = next(e for e in log.events if e.kind == "tool.result")
    prop = next(e for e in log.events if e.kind == "tool.proposed")
    assert res.parent_seq == prop.seq
    assert res.actor == "server:toy"
    assert all(e.on_behalf_of == "tester" for e in log.events)
    assert kinds(log)[:4] == ["run.started", "prompt.pinned", "tools.listed", "input.received"]
    check_log(log)


async def _step_budget(tmp_path, profile, variant):
    script = [make_response(tool_calls=[call(i, args={"text": "x"})]) for i in range(10)]
    result, log, _ = await go(tmp_path, profile, script, variant, Budgets(steps=2, tokens=10**9))
    assert result.status == "budget_exhausted"
    assert kinds(log).count("model.request") == 2
    assert log.events[-1].payload["status"] == "budget_exhausted"
    assert log.events[-1].payload["reason"] == "budget:steps"
    check_log(log)


async def _unknown_tool_and_bad_args_go_back_to_model(tmp_path, profile, variant):
    script = [
        make_response(tool_calls=[call(1, name="format_disk", args={})]),
        make_response(tool_calls=[call(2, parse_error="bad json")]),
        make_response(text="done"),
    ]
    result, log, _ = await go(tmp_path, profile, script, variant)
    results = [e for e in log.events if e.kind == "tool.result"]
    assert [r.payload["is_error"] for r in results] == [True, True]
    assert UNKNOWN_TOOL_TEXT[variant] in results[0].payload["text"]
    assert "could not parse arguments: bad json" in results[1].payload["text"]
    assert result.status == "completed"
    check_log(log)


async def _three_parse_failures_halt(tmp_path, profile, variant):
    script = [make_response(tool_calls=[call(i, parse_error="bad")]) for i in range(5)]
    result, log, _ = await go(tmp_path, profile, script, variant)
    assert result.status == "halted"
    assert result.steps == 3
    assert log.events[-1].payload["reason"] == "parse_failures"
    check_log(log)


async def _adapter_failure_marks_errored(tmp_path, profile, variant):
    result, log, _ = await go(tmp_path, profile, [ModelUnavailable("down")], variant)
    assert result.status == "errored"
    assert result.final_text is None
    last = log.events[-1]
    assert last.kind == "run.finished"
    assert last.payload["status"] == "errored"
    assert "ModelUnavailable" in last.payload["error"]
    check_log(log)


async def _refusal(tmp_path, profile, variant):
    result, log, _ = await go(tmp_path, profile, [make_response(text="no", stop_reason="refusal")], variant)
    assert result.status == "refused"
    check_log(log)


async def _model_refused_exception(tmp_path, profile, variant):
    result, log, _ = await go(tmp_path, profile, [ModelRefused("nope")], variant)
    assert result.status == "refused"
    check_log(log)


async def _log_verifies_after_budget_tokens(tmp_path, profile, variant):
    script = [make_response(tool_calls=[call(i, args={"text": "x"})]) for i in range(5)]
    result, log, _ = await go(tmp_path, profile, script, variant, Budgets(tokens=20))
    assert result.status == "budget_exhausted"
    assert log.events[-1].payload["reason"] == "budget:tokens"
    check_log(log)


M1_CASES = {
    f.__name__.lstrip("_"): f
    for f in (
        _completes_on_no_tool_call,
        _step_budget,
        _unknown_tool_and_bad_args_go_back_to_model,
        _three_parse_failures_halt,
        _adapter_failure_marks_errored,
        _refusal,
        _model_refused_exception,
        _log_verifies_after_budget_tokens,
    )
}


@pytest.mark.parametrize("variant", ["direct", "pipeline"])
@pytest.mark.parametrize("case", sorted(M1_CASES))
async def test_m1_loop_tests_still_pass(tmp_path, profile, case, variant):
    await M1_CASES[case](tmp_path, profile, variant)


def test_pipeline_is_lifecycle_and_direct_is_not(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    try:
        p = make_pipeline(log, FakeAdapter(profile, []), Budgets(tokens=10), BudgetState())
        assert isinstance(p, Lifecycle)
        assert not isinstance(DirectModelCaller(FakeAdapter(profile, []), log), Lifecycle)
    finally:
        log.close()


# --- decisions per dispatched call ------------------------------------------------------------


async def test_decisions_logged_per_call(tmp_path, profile):
    script = [
        make_response(tool_calls=[call(1, args={"text": "a b"}), call(2, args={"text": "c"})]),
        make_response(tool_calls=[call(3, args={"text": "d e f"}), call(4, args={"nope": 1})]),
        make_response(text="done"),
    ]
    result, log, _ = await go(tmp_path, profile, script, "pipeline")
    assert result.status == "completed"
    events = log.events
    dispatched = [e for e in events if e.kind == "tool.dispatched"]
    assert len(dispatched) == 3  # the call with invalid args is denied, never dispatched
    tool_gates = REQUIRED_BUNDLE_M2 - {"budget"}
    for d in dispatched:
        before = [e for e in events[: d.seq] if e.kind == "decision.made"]
        ids = {e.payload["interceptor"].split("@")[0] for e in before if e.payload["args_hash"] == d.payload["args_hash"]}
        assert tool_gates <= ids, (d.payload, ids)
        assert any(e.payload["interceptor"] == "budget@1" for e in before)
    hooks = {e.payload["hook"] for e in events if e.kind == "decision.made"}
    assert {"pre_tool_call", "gavel.loop_tick"} <= hooks
    check_log(log)


# --- model path, halts and lifecycle ----------------------------------------------------------


class Gate:
    kind = Kind.GATE
    version = "1"
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 50

    def __init__(self, id, hook, verdict):
        self.id = id
        self.hooks = frozenset({hook})
        self.verdict = verdict
        self.seen = []

    async def evaluate(self, ctx):
        self.seen.append(ctx)
        return self.verdict


@pytest.mark.parametrize("hook", [Hook.PRE_MODEL_CALL, Hook.POST_MODEL_CALL])
async def test_model_hook_deny_halts_run(tmp_path, profile, hook):
    g = Gate("stop", hook, Deny("no_model"))
    result, log, adapter = await go(tmp_path, profile, [make_response(text="hi")], "pipeline", extra=[g])
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "no_model"
    assert len(adapter.requests) == (0 if hook == Hook.PRE_MODEL_CALL else 1)
    assert g.seen[0].model_request is not None
    if hook == Hook.POST_MODEL_CALL:
        assert g.seen[0].model_response["text"] == "hi"
    check_log(log)


async def test_loop_tick_halt_is_halted_not_budget(tmp_path, profile):
    g = Gate("stuck", Hook.LOOP_TICK, Halt("stuck"))
    result, log, adapter = await go(tmp_path, profile, [make_response(text="hi")], "pipeline", extra=[g])
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "stuck"
    assert adapter.requests == []
    check_log(log)


async def test_tool_halt_finishes_run_halted(tmp_path, profile):
    g = Gate("kill", Hook.PRE_TOOL_CALL, Halt("kill_switch"))
    script = [make_response(tool_calls=[call(1, args={"text": "a"})]), make_response(text="never")]
    result, log, _ = await go(tmp_path, profile, script, "pipeline", extra=[g])
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "kill_switch"
    assert "tool.dispatched" not in kinds(log)
    assert kinds(log).count("model.request") == 1
    check_log(log)


async def test_output_hook_sees_final_text(tmp_path, profile):
    g = Gate("out", Hook.OUTPUT, None)
    result, log, _ = await go(tmp_path, profile, [make_response(text="final")], "pipeline", extra=[g])
    assert result.status == "completed" and result.final_text == "final"
    assert any(e.kind == "decision.made" and e.payload["hook"] == "output" for e in log.events)


async def test_missing_bundle_refuses_to_start(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, Principal("tester", "h", "standard", "s"), None, adapter=FakeAdapter(profile, []))
    from gavel.intercept.bundle import BundleMissing

    with pytest.raises(BundleMissing):
        await run("x", profile=profile, model=p, tools=p, log=log, principal="tester")
    log.close()
    events, _ = read_events(log.run_dir / "events.jsonl")
    assert events[-1].payload == {"status": "refused_to_start", "missing": sorted(REQUIRED_BUNDLE_M2)}
    assert "model.request" not in [e.kind for e in events]


def test_cli_refuses_to_start_without_bundle(tmp_path, monkeypatch, capsys, profile):
    import gavel.cli.run as cli_run

    monkeypatch.setattr(cli_run, "make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    monkeypatch.setattr(cli_run, "required_interceptors", lambda *a, **k: [])
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path), "t"]) == 1
    assert "refused to start: missing approval_gate, arg_validate, budget, manifest_gate, tool_pin" in (
        capsys.readouterr().out
    )


def test_cli_default_pipeline_shares_manifests(monkeypatch, tmp_path, profile):
    import gavel.cli.run as cli_run

    seen = {}
    real = cli_run.Pipeline

    def spy(*a, **k):
        p = real(*a, **k)
        seen["p"] = p
        return p

    monkeypatch.setattr(cli_run, "Pipeline", spy)
    monkeypatch.setattr(cli_run, "make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path), "t"]) == 0
    p = seen["p"]
    gate = next(i for i in p.interceptors if i.id == "manifest_gate")
    assert gate.manifests is p.manifests is MANIFESTS
    assert MANIFESTS["word_count"].risk == "read"
    assert {i.id for i in p.interceptors} == set(REQUIRED_BUNDLE_M2)
    assert type(p.approval_port).__name__ == "CLIApprovalPort"


# --- replay through ReplayWrap ---------------------------------------------------------------


def _boom(*a, **k):
    raise AssertionError("live call during replay")


def test_replay_through_pipeline_zero_calls(tmp_path, monkeypatch, profile):
    c1 = call(1, args={"text": "a b c"})
    adapter = FakeAdapter(profile, [make_response(tool_calls=[c1]), make_response("three words")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: adapter)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path / "runs"), "count"]) == 0
    (run_dir,) = list((tmp_path / "runs").iterdir())
    recorded, _ = read_events(run_dir / "events.jsonl")
    assert "tool.dispatched" in [e.kind for e in recorded]

    monkeypatch.setattr("gavel.models.factory.make_adapter", _boom)
    monkeypatch.setattr("gavel.cli.run.make_adapter", _boom)
    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], _boom))
    monkeypatch.setattr(FakeAdapter, "complete", _boom)
    from gavel.mcp import dispatch

    monkeypatch.setattr(dispatch.Dispatcher, "call", _boom)
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff
    replayed, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert [e.kind for e in replayed] == [e.kind for e in recorded]
    assert all(e.mode == "replay" for e in replayed)


def test_replay_reproduces_approvals(tmp_path, monkeypatch, profile):
    """A destructive tool: approve; then edit, whose re-run chain escalates again and is approved. Replay
    serves all three decisions and the same approval ids."""
    from gavel.tools.manifest import ToolManifest

    monkeypatch.setitem(
        MANIFESTS,
        "word_count",
        ToolManifest(tool="word_count", server="toy", risk="destructive", model_visible=True, category="text"),
    )
    script = [
        make_response(tool_calls=[call(1, args={"text": "a b"})]),
        make_response(tool_calls=[call(2, args={"text": "x"})]),
        make_response("done"),
    ]
    port = ScriptedApprovalPort(
        [
            ApprovalDecision("approve", "human:a"),
            ApprovalDecision("edit", "human:a", {"text": "p q r"}),
            ApprovalDecision("approve", "human:a"),
        ]
    )
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    p = make_pipeline(log, FakeAdapter(profile, script), budgets, state, port=port, principal="user:t")
    import asyncio

    result = asyncio.run(
        run(
            "count", profile=profile, model=p, tools=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "qwen3-8b"},
        )
    )
    log.close()
    assert result.status == "completed"
    texts = [e.payload["text"] for e in log.events if e.kind == "tool.result"]
    assert texts == ['{"words": 2}', '{"words": 3}']
    resolved = [e.payload for e in log.events if e.kind == "approval.resolved"]
    assert [r["action"] for r in resolved] == ["approve", "edit", "approve"]
    assert resolved[1]["edited_args"] == {"text": "p q r"}
    assert len([e for e in log.events if e.kind == "tool.dispatched"]) == 2

    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], _boom))
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_replay_wrap_is_outermost_and_inactive_live(tmp_path, profile):
    w = ReplayWrap([], None)
    assert (w.id, w.version, w.kind, w.priority) == ("replay", "1", Kind.WRAP, 0)
    assert w.hooks == frozenset({Hook.WRAP_MODEL, Hook.WRAP_TOOL})
    # In a live pipeline ReplayWrap passes straight through to the adapter and the dispatcher.
    script = [make_response(tool_calls=[call(1, args={"text": "a"})]), make_response("ok")]
    import asyncio

    result, log, adapter = asyncio.run(go(tmp_path, profile, script, "pipeline", extra=[w]))
    assert result.status == "completed"
    assert len(adapter.requests) == 2
    assert "tool.dispatched" in kinds(log)


async def test_model_cache_wrap(tmp_path, profile):
    w = ModelCacheWrap(ModelCache(tmp_path / "cache"), profile)
    assert (w.id, w.kind, w.priority, w.hooks) == ("model_cache", Kind.WRAP, 10, frozenset({Hook.WRAP_MODEL}))
    r1, _, a1 = await go(tmp_path / "a", profile, [make_response("cached")], "pipeline", extra=[w])
    assert r1.final_text == "cached" and len(a1.requests) == 1
    r2, _, a2 = await go(tmp_path / "b", profile, [], "pipeline", extra=[w])
    assert r2.status == "completed" and r2.final_text == "cached"
    assert a2.requests == []


def test_cli_cache_uses_model_cache_wrap(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    first = FakeAdapter(load_profile("qwen3-8b"), [make_response("from model")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: first)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", "runs", "--cache", "t"]) == 0
    second = FakeAdapter(load_profile("qwen3-8b"), [])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: second)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", "runs", "--cache", "t"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("from model")
    assert len(first.requests) == 1 and second.requests == []


# --- fix round 1 (R29) -----------------------------------------------------------------------


def test_post_model_halt_records_response_and_replays(tmp_path, profile):
    import asyncio

    def gate():
        return Gate("post_stop", Hook.POST_MODEL_CALL, Deny("bad_output"))

    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    adapter = FakeAdapter(profile, [make_response("leaked")])
    p = make_pipeline(log, adapter, budgets, state, extra=[gate()], principal="user:t")
    result = asyncio.run(
        run(
            "count", profile=profile, model=p, tools=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "qwen3-8b"},
        )
    )
    log.close()
    assert result.status == "halted"
    ks = kinds(log)
    assert ks[-2:] == ["model.response", "run.finished"]
    assert log.events[-1].payload["reason"] == "bad_output"
    assert "response" in log.events[-2].blobs
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[gate()])
    assert report.equal is True, report.first_diff


async def test_startup_exception_seals_log(tmp_path, profile, monkeypatch):
    async def boom(self):
        raise RuntimeError("startup broke")

    monkeypatch.setattr(Pipeline, "agent_startup", boom)
    result, log, adapter = await go(tmp_path, profile, [make_response("x")], "pipeline")
    assert result.status == "errored"
    assert log.events[-1].kind == "run.finished"
    assert log.events[-1].payload["error"] == "RuntimeError: startup broke"
    assert adapter.requests == []
    check_log(log)


async def test_input_exception_seals_log(tmp_path, profile, monkeypatch):
    async def boom(self, task):
        raise ValueError("bad input")

    monkeypatch.setattr(Pipeline, "input", boom)
    result, log, _ = await go(tmp_path, profile, [make_response("x")], "pipeline")
    assert result.status == "errored"
    assert log.events[-1].payload["error"] == "ValueError: bad input"
    check_log(log)


async def test_shutdown_exception_after_halt_seals_log(tmp_path, profile, monkeypatch):
    async def boom(self):
        raise RuntimeError("shutdown broke")

    monkeypatch.setattr(Pipeline, "agent_shutdown", boom)
    g = Gate("stuck", Hook.LOOP_TICK, Halt("stuck"))
    result, log, _ = await go(tmp_path, profile, [make_response("x")], "pipeline", extra=[g])
    assert result.status == "errored"
    assert log.events[-1].kind == "run.finished"
    assert log.events[-1].payload["error"] == "RuntimeError: shutdown broke"
    check_log(log)


async def test_fingerprint_lists_active_interceptors(tmp_path, profile):
    w = ReplayWrap([], None)
    _, log, _ = await go(tmp_path / "p", profile, [make_response("x")], "pipeline", extra=[w])
    fp = log.events[0].payload["fingerprint"]
    expected = sorted(
        (
            {"id": i, "version": "1", "mode": "enforce", "kind": k, "priority": pr}
            for i, k, pr in [
                ("manifest_gate", "gate", 10), ("tool_pin", "gate", 20), ("arg_validate", "transform", 30),
                ("approval_gate", "gate", 90), ("budget", "gate", 10),
            ]
        ),
        key=lambda d: (d["id"], d["version"]),
    )
    assert fp["interceptors"] == expected  # ReplayWrap is policy-neutral, so live and replay match
    _, dlog, _ = await go(tmp_path / "d", profile, [make_response("x")], "direct")
    assert dlog.events[0].payload["fingerprint"]["interceptors"] == []


async def test_replay_wrap_keeps_first_divergence():
    from gavel.intercept.builtin.replay import ReplayDivergence
    from gavel.intercept.contract import InterceptContext

    w = ReplayWrap([], None)
    ctx = InterceptContext(
        hook=Hook.WRAP_MODEL, run_id="r", step_id="step-1", seq=0, mode="replay",
        principal=Principal("u", "h", "standard", "s"), actor="harness", on_behalf_of="u",
        model_request={"a": 1}, attrs={"run_mode": "replay"},
    )
    for _ in range(2):
        with pytest.raises(ReplayDivergence):
            await w.around(ctx, None)
    assert w.divergence is not None and w.divergence.step == 1


# --- final review I2: the wall-clock budget starts at run start -------------------------------


async def test_wall_clock_starts_at_run_started_not_state_construction(tmp_path, profile):
    import time

    # A BudgetState built 1000 s before the run (a slow adapter import, a pipeline build) charges nothing.
    state = BudgetState(started=time.monotonic() - 1000)
    budgets = Budgets(tokens=profile.token_budget, wall_s=500)
    log = EventLog.create(tmp_path / "run")
    p = make_pipeline(log, FakeAdapter(profile, [make_response("ok")]), budgets, state)
    result = await run(
        "t", profile=profile, model=p, tools=p, log=log, principal="tester", budgets=budgets, budget_state=state
    )
    log.close()
    assert result.status == "completed"
    (tick,) = [e for e in log.events if e.kind == "budget.tick"]
    assert tick.payload["elapsed_ms"] < 60_000


def test_budget_state_start_resets_clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("gavel.core.budgets.time.monotonic", lambda: now[0])
    state = BudgetState()
    now[0] = 148.75  # the 48.75 s the reviewer measured before run.started
    state.start()
    now[0] = 149.0
    assert state.elapsed_ms() == 250


# --- final review I4: tool.result actor ---------------------------------------------------------


def test_tool_result_actor_harness_unless_dispatched_and_replays_equal(tmp_path, profile):
    import asyncio

    script = [
        make_response(tool_calls=[call(1, name="ghost", args={}), call(2, args={"text": "a b"})]),
        make_response(tool_calls=[call(3, parse_error="bad json")]),
        make_response("done"),
    ]
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    p = make_pipeline(log, FakeAdapter(profile, script), budgets, state, principal="user:t")
    result = asyncio.run(
        run(
            "count", profile=profile, model=p, tools=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "qwen3-8b"},
        )
    )
    log.close()
    assert result.status == "completed"
    actors = [(e.payload["name"], e.actor) for e in log.events if e.kind == "tool.result"]
    assert actors == [("ghost", "harness"), ("word_count", "server:toy"), ("word_count", "harness")]
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal is True, report.first_diff


# --- final review I5: a governed run is one object ----------------------------------------------


@pytest.mark.parametrize("wiring", ["pipeline_model_direct_tools", "direct_model_pipeline_tools"])
async def test_mixed_wiring_refused_before_anything_is_logged(tmp_path, profile, wiring):
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, [make_response("x")])
    budgets = Budgets(tokens=profile.token_budget)
    p = make_pipeline(log, adapter, budgets, BudgetState())
    direct_model = DirectModelCaller(adapter, log)
    direct_tools = DirectToolRunner({"word_count": (toy.WORD_COUNT, toy.word_count)}, log)
    model, tools = (p, direct_tools) if wiring == "pipeline_model_direct_tools" else (direct_model, p)
    with pytest.raises(TypeError, match="same Pipeline"):
        await run("t", profile=profile, model=model, tools=tools, log=log, principal="tester")
    log.close()
    assert log.events == [] and adapter.requests == []


# --- final review cheap item: a failed sync in finish() leaves exactly one run.finished ------------


async def test_sync_failure_in_finish_seals_once(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    budgets = Budgets(tokens=profile.token_budget)
    p = make_pipeline(log, FakeAdapter(profile, [make_response("ok")]), budgets, BudgetState())
    real_sync, failed = log.sync, []

    def flaky_sync():
        if log.last is not None and log.last.kind == "run.finished" and not failed:
            failed.append(True)
            raise OSError("disk gone")
        real_sync()

    log.sync = flaky_sync
    result = await run("t", profile=profile, model=p, tools=p, log=log, principal="tester", budgets=budgets)
    log.close()
    finished = [e for e in log.events if e.kind == "run.finished"]
    assert failed and len(finished) == 1
    assert result.status == finished[0].payload["status"]

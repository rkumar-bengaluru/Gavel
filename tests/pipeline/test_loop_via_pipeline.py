"""Task 22: the loop runs through the interceptor Pipeline (design 9.1, 11.1)."""

from __future__ import annotations

import json

import pytest
from conftest import DirectPort, FakeAdapter, ScriptedApprovalPort, make_response

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.cli.main import main
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.core.ports import GovernedPort
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.bundle import REQUIRED_BUNDLE, required_interceptors
from gavel.intercept.contract import Deny, Halt, Hook, Kind, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ModelRefused, ModelUnavailable, ToolCallReq
from gavel.models.cache import ModelCache
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import TOOLS, local_registry, toy
from gavel.tools.manifest import ToolManifest

SPECS = [spec for spec, _ in TOOLS.values()]
FNS = {name: fn for name, (_, fn) in TOOLS.items()}


@pytest.fixture
def profile():
    return load_profile("test-frontier")


def call(i, name="word_count", args=None, parse_error=None):
    return ToolCallReq(
        id=f"c{i}",
        name=name,
        args=args,
        raw_args=None if args is not None else "{bad",
        parse_error=parse_error,
    )


def make_pipeline(log, adapter, budgets, state, *, extra=(), port=None, principal="tester", registry=None):
    registry = registry or local_registry()
    ex = InProcessChangeExecutor(registry)
    return Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *extra],
        log,
        Principal(user=principal, host="h", elevation="standard", session_id="s"),
        port or ScriptedApprovalPort([]),
        tools=FNS,
        registry=registry,
        adapter=adapter,
        executor=ex,
    )


async def go(tmp_path, profile, script, variant, budgets=None, extra=()):
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, script)
    if variant == "direct":
        port = DirectPort(adapter, {"word_count": (toy.WORD_COUNT, toy.word_count)}, log, budgets=budgets)
        state = None
    else:
        state = BudgetState()
        b = budgets or Budgets(tokens=profile.token_budget)
        port = make_pipeline(log, adapter, b, state, extra=extra)
    result = await run(
        "count",
        profile=profile,
        port=port,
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
    # The parent is the call's own tool.dispatched when one was written (the pipeline), else its proposal.
    parent = next((e for e in log.events if e.kind == "tool.dispatched"), None) or next(
        e for e in log.events if e.kind == "tool.proposed"
    )
    assert (variant == "pipeline") == (parent.kind == "tool.dispatched")
    assert res.parent_seq == parent.seq
    assert res.actor == "server:toy"
    assert all(e.on_behalf_of == "tester" for e in log.events)
    # Only the Pipeline lists manifests; manifest.loaded comes first, then one tools.listed per server, then
    # the agent_startup gates (wam_config abstains: no windows-admin-mcp configured, so no harness read).
    head = ["run.started", "prompt.pinned"] + (["manifest.loaded"] if variant == "pipeline" else [])
    startup = ["decision.made"] if variant == "pipeline" else []
    assert kinds(log)[: len(head) + 2 + len(startup)] == [*head, "tools.listed", *startup, "input.received"]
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


def test_pipeline_and_direct_port_are_governed_ports(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    try:
        p = make_pipeline(log, FakeAdapter(profile, []), Budgets(tokens=10), BudgetState())
        assert isinstance(p, GovernedPort)
        assert isinstance(DirectPort(FakeAdapter(profile, []), {}, log), GovernedPort)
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
    tool_gates = set(REQUIRED_BUNDLE) - {"budget", "snapshot", "rollback", "settle_verify"}  # the wraps skip reads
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


async def test_loop_tick_decision_has_next_step_id(tmp_path, profile):
    """Plan C8: a loop_tick decision carries the id of the step it gates, step-{steps + 1}."""
    script = [make_response(tool_calls=[call(1, args={"text": "a"})]), make_response(text="one")]
    result, log, _ = await go(tmp_path, profile, script, "pipeline")
    assert result.status == "completed"
    ticks = [e for e in log.events if e.kind == "decision.made" and e.payload["hook"] == Hook.LOOP_TICK.value]
    assert {e.payload["interceptor"] for e in ticks} == {"budget@1"}
    assert [e.step_id for e in ticks] == ["step-1", "step-2"]
    budget_ticks = [e for e in log.events if e.kind == "budget.tick"]
    assert [e.step_id for e in budget_ticks] == ["step-1", "step-2"]  # the step each decision gated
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
        await run("x", profile=profile, port=p, log=log, principal="tester")
    log.close()
    events, _ = read_events(log.run_dir / "events.jsonl")
    assert events[-1].payload == {"status": "refused_to_start", "missing": sorted(REQUIRED_BUNDLE)}
    assert "model.request" not in [e.kind for e in events]


def test_cli_refuses_to_start_without_bundle(tmp_path, monkeypatch, capsys, profile):
    import gavel.cli.run as cli_run

    monkeypatch.setattr(cli_run, "make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    monkeypatch.setattr("gavel.study.assemble.required_interceptors", lambda *a, **k: [])
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "t"]) == 1
    missing = ("approval_gate, arg_validate, budget, ledger, manifest_gate, policy_gate, rollback, settle_verify, "
               "snapshot, target_resolve, tool_pin")
    assert f"refused to start: missing {missing}" in capsys.readouterr().out


def test_cli_default_pipeline_shares_registry(monkeypatch, tmp_path, profile):
    import gavel.cli.run as cli_run
    from gavel.study import assemble

    seen = {}
    real = assemble.Pipeline

    def spy(*a, **k):
        p = real(*a, **k)
        seen["p"] = p
        return p

    monkeypatch.setattr(assemble, "Pipeline", spy)
    monkeypatch.setattr(cli_run, "make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "t"]) == 0
    p = seen["p"]
    gate = next(i for i in p.interceptors if i.id == "manifest_gate")
    assert gate.registry is p.registry
    assert p.registry.manifest(("toy", "word_count")).risk == "read"
    assert {i.id for i in p.interceptors} == set(REQUIRED_BUNDLE) | {"wam_config"}
    assert type(p.approval_port).__name__ == "CLIApprovalPort"


# --- replay cut at the adapter and the transport (Task 2b) ---------------------------------------------------------


def _boom(*a, **k):
    raise AssertionError("live call during replay")


def test_replay_through_pipeline_zero_calls(tmp_path, monkeypatch, profile):
    c1 = call(1, args={"text": "a b c"})
    adapter = FakeAdapter(profile, [make_response(tool_calls=[c1]), make_response("three words")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "runs"), "count"]) == 0
    (run_dir,) = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]  # not ledger.sqlite (D18)
    recorded, _ = read_events(run_dir / "events.jsonl")
    assert "tool.dispatched" in [e.kind for e in recorded]

    monkeypatch.setattr("gavel.models.factory.make_adapter", _boom)
    monkeypatch.setattr("gavel.cli.run.make_adapter", _boom)
    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], _boom))
    monkeypatch.setattr(FakeAdapter, "complete", _boom)
    from gavel.mcp import dispatch

    monkeypatch.setattr(dispatch.LocalToolTransport, "call", _boom)  # the RecordedTransport serves every route
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff
    replayed, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert [e.kind for e in replayed] == [e.kind for e in recorded]
    assert all(e.mode == "replay" for e in replayed)


def _destructive_registry(servers=(), artifacts=False):
    registry = local_registry(servers, artifacts=artifacts)
    registry.manifests[("toy", "word_count")] = ToolManifest(
        tool="word_count", server="toy", risk="destructive", model_visible=True, category="text"
    )
    return registry


def test_replay_reproduces_approvals(tmp_path, monkeypatch, profile):
    """A destructive tool: edit, whose re-run chain escalates again and is approved. Replay serves both decisions
    and the same approval ids. (One call: since Task 13a the unverifiable destructive call halts the run.)"""
    registry = _destructive_registry()
    monkeypatch.setattr("gavel.replay.exact.local_registry", _destructive_registry)
    script = [
        make_response(tool_calls=[call(2, args={"text": "x"})]),
        make_response("done"),
    ]
    port = ScriptedApprovalPort(
        [
            ApprovalDecision("edit", "human:a", {"text": "p q r"}),
            ApprovalDecision("approve", "human:a"),
            ApprovalDecision("reject", "human:a"),  # [h]alt on the post-execution card (Task 14)
        ]
    )
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    p = make_pipeline(
        log, FakeAdapter(profile, script), budgets, state, port=port, principal="user:t", registry=registry
    )
    import asyncio

    result = asyncio.run(
        run(
            "count", profile=profile, port=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "test-frontier"},
        )
    )
    log.close()
    # The destructive call has no settle spec: no finding, its entry stays open and 6.7 plans unknown for it
    # (ledger_escalate), so the run halts for the human (Task 13a fix round 1).
    assert result.status == "halted" and log.events[-1].payload["reason"] == "escalated:word_count:unknown"
    texts = [e.payload["text"] for e in log.events if e.kind == "tool.result"]
    assert texts == ['{"words": 3}']
    resolved = [e.payload for e in log.events if e.kind == "approval.resolved"]
    assert [r["action"] for r in resolved] == ["edit", "approve", "reject"]
    post = [e.payload for e in log.events if e.kind == "approval.requested" and e.payload.get("kind")]
    assert [(p["kind"], p["response"]) for p in post] == [("post_execution", "ledger_escalate")]
    assert resolved[0]["edited_args"] == {"text": "p q r"}
    assert len([e for e in log.events if e.kind == "tool.dispatched"]) == 1

    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], _boom))
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_recorded_adapter_builds_no_payload(tmp_path, profile):
    from gavel.core.blobs import BlobStore
    from gavel.replay.recorded import RecordedAdapter

    a = RecordedAdapter([], BlobStore(tmp_path / "blobs"), profile)
    assert a.profile is profile
    with pytest.raises(RuntimeError):
        a.build_payload(None)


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
    first = FakeAdapter(load_profile("test-frontier"), [make_response("from model")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: first)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", "runs", "--cache", "t"]) == 0
    second = FakeAdapter(load_profile("test-frontier"), [])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: second)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", "runs", "--cache", "t"]) == 0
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
            "count", profile=profile, port=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "test-frontier"},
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
    assert result.status == "halted"  # Task 16: a shutdown failure no longer replaces the halt
    assert log.events[-1].kind == "run.finished"
    assert log.events[-1].payload["reason"] == "stuck"
    assert log.events[-1].payload["shutdown_error"] == "RuntimeError: shutdown broke"
    check_log(log)


async def test_fingerprint_lists_active_interceptors(tmp_path, profile):
    w = ModelCacheWrap(ModelCache(tmp_path / "cache"), profile)
    _, log, _ = await go(tmp_path / "p", profile, [make_response("x")], "pipeline", extra=[w])
    fp = log.events[0].payload["fingerprint"]["config"]["port"]
    expected = sorted(
        (
            {"id": i, "version": "2" if i in ("wam_config", "arg_validate") else "1", "mode": "enforce", "kind": k, "priority": pr}
            for i, k, pr in [
                ("manifest_gate", "gate", 10), ("tool_pin", "gate", 20), ("arg_validate", "transform", 30),
                ("target_resolve", "transform", 35),
                ("approval_gate", "gate", 90), ("budget", "gate", 10), ("ledger", "gate", 40), ("policy_gate", "gate", 60),
                ("wam_config", "gate", 10), ("snapshot", "wrap", 20), ("rollback", "wrap", 30),
                ("settle_verify", "wrap", 40),
            ]
        ),
        key=lambda d: (d["id"], d["version"]),
    )
    assert fp["interceptors"] == expected  # ModelCacheWrap is policy-neutral, so cached and uncached runs match
    _, dlog, _ = await go(tmp_path / "d", profile, [make_response("x")], "direct")
    assert dlog.events[0].payload["fingerprint"]["config"]["port"]["interceptors"] == []


async def test_recorded_adapter_keeps_first_divergence(tmp_path, profile):
    from gavel.core.blobs import BlobStore
    from gavel.models.base import ModelRequest
    from gavel.replay.exact import ReplayDivergence
    from gavel.replay.recorded import RecordedAdapter

    a = RecordedAdapter([], BlobStore(tmp_path / "blobs"), profile)
    req = ModelRequest.model_validate({"system": "s", "messages": [], "tools": [], "max_tokens": 1, "seed": None, "sampling": {}})
    for _ in range(2):
        with pytest.raises(ReplayDivergence):
            await a.complete(req)
    assert a.divergence is not None and a.divergence.step == 1


# --- final review I2: the wall-clock budget starts at run start -------------------------------


async def test_wall_clock_starts_at_run_started_not_state_construction(tmp_path, profile):
    import time

    # A BudgetState built 1000 s before the run (a slow adapter import, a pipeline build) charges nothing.
    state = BudgetState(started=time.monotonic() - 1000)
    budgets = Budgets(tokens=profile.token_budget, wall_s=500)
    log = EventLog.create(tmp_path / "run")
    p = make_pipeline(log, FakeAdapter(profile, [make_response("ok")]), budgets, state)
    result = await run(
        "t", profile=profile, port=p, log=log, principal="tester", budgets=budgets, budget_state=state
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
            "count", profile=profile, port=p, log=log, principal="user:t",
            budgets=budgets, budget_state=state, extra_fingerprint={"profile_name": "test-frontier"},
        )
    )
    log.close()
    assert result.status == "completed"
    actors = [(e.payload["name"], e.actor) for e in log.events if e.kind == "tool.result"]
    assert actors == [("ghost", "harness"), ("word_count", "server:toy"), ("word_count", "harness")]
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal is True, report.first_diff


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
    result = await run("t", profile=profile, port=p, log=log, principal="tester", budgets=budgets)
    log.close()
    finished = [e for e in log.events if e.kind == "run.finished"]
    assert failed and len(finished) == 1
    assert result.status == finished[0].payload["status"]

"""finish and escalate end the run through the Pipeline (M6 D5): after the halt checks (F30), finish through the
output hook, escalate as escalation.raised. Also which registries carry the core tools (F19, P2) and read-only host
mode's refusal of them (P8)."""

from __future__ import annotations

import json

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from fakes import SMALL_TEST
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.change.executor import InProcessChangeExecutor
from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.core_tools import CORE_SPECS
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.servers import ServerSpec
from gavel.windows import host as windows_host

FNS = {name: fn for name, (_, fn) in TOOLS.items()}
CORE = sorted(s.name for s in CORE_SPECS)
WAM = "windows-admin-mcp"


@pytest.fixture
def small():
    return load_profile("test-frontier", SMALL_TEST)


def call(i: int, name: str, args: dict) -> ToolCallReq:
    return ToolCallReq(id=f"c{i}", name=name, args=args, raw_args=None, parse_error=None)


class Gate:
    kind = Kind.GATE
    version = "1"
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 50

    def __init__(self, id, hook, verdict):
        self.id, self.hooks, self.verdict = id, frozenset({hook}), verdict
        self.seen = []

    async def evaluate(self, ctx):
        self.seen.append(ctx)
        return self.verdict


async def go(tmp_path, profile, script, extra=(), core=True):
    log = EventLog.create(tmp_path / "run")
    registry = local_registry(artifacts=True, core=core)
    state, budgets = BudgetState(), Budgets(tokens=profile.token_budget)
    ex = InProcessChangeExecutor(registry)
    port = Pipeline([*required_interceptors(registry, budgets, state, ex), *extra], log,
                    Principal(user="tester", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
                    tools=FNS, artifacts=True, registry=registry, adapter=FakeAdapter(profile, script), executor=ex)
    result = await run("count", profile=profile, port=port, log=log, principal="tester", budgets=budgets,
                       budget_state=state)
    rep = verify_log(log.run_dir / "events.jsonl")
    assert rep.status == "intact" and rep.sealed
    return result, log


def results(log) -> list[dict]:
    return [e.payload for e in log.events if e.kind == kinds.TOOL_RESULT]


async def test_finish_completes_with_summary(tmp_path, small):
    out = Gate("out", Hook.OUTPUT, None)
    script = [make_response(tool_calls=[call(1, "finish", {"summary": "Counted: 2 words."})])]
    result, log = await go(tmp_path, small, script, extra=[out])
    assert result.status == "completed" and result.final_text == "Counted: 2 words." and result.steps == 1
    assert [ctx.attrs["text"] for ctx in out.seen] == ["Counted: 2 words."]  # the output hook ran, on the summary
    (r,) = results(log)
    assert (r["name"], r["text"], r["is_error"], r["origin"]) == ("finish", "Gavel: noted.", False, "dispatched")
    assert log.events[-1].payload["status"] == "completed"
    assert kinds.ESCALATION_RAISED not in [e.kind for e in log.events]


async def test_escalate_halts_escalated_model(tmp_path, small):
    script = [make_response(tool_calls=[call(1, "escalate", {"reason": "the service name is unclear"})])]
    result, log = await go(tmp_path, small, script)
    assert result.status == "halted" and result.final_text is None
    (esc,) = [e for e in log.events if e.kind == kinds.ESCALATION_RAISED]
    assert esc.payload == {"source": "model", "reason": "the service name is unclear", "call_id": "c1"}
    assert esc.step_id == "step-1" and esc.actor == "harness"
    assert log.events[-1].payload["status"] == "halted" and log.events[-1].payload["reason"] == "escalated:model"


async def test_finish_and_escalate_in_one_batch_are_both_denied(tmp_path, small):
    """D12 (Ruling R25, superseding R6's ordering): a terminal call that shares its response with another call is
    denied by ArgValidate (terminal_not_alone) and never ends the run; the next step may finish alone."""
    script = [make_response(tool_calls=[call(1, "finish", {"summary": "all done"}),
                                        call(2, "escalate", {"reason": "not sure it worked"})]),
              make_response(tool_calls=[call(3, "finish", {"summary": "ok"})])]
    result, log = await go(tmp_path, small, script)
    first = results(log)[:2]
    assert [(r["name"], r["origin"], r["is_error"]) for r in first] == [
        ("finish", "harness", True), ("escalate", "harness", True)]
    denied = [e.payload for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["reason"] == "terminal_not_alone"]
    assert [d["tool"] for d in denied] == ["finish", "escalate"] and all(d["finding"] for d in denied)
    assert not [e for e in log.events if e.kind == kinds.ESCALATION_RAISED]
    assert result.status == "completed" and result.final_text == "ok" and result.steps == 2


async def test_halt_before_terminal(tmp_path, small, monkeypatch):
    """F30: a post_tool_call halt set during a batch ends the run halted with the halt's reason, whatever else the
    batch held. Under D12 the batched finish is denied (terminal_not_alone) and never ends the run itself; the
    halt is set as the post-execution escalation sets it (`Pipeline.halted`, approvals.escalate_after), once the
    batch's calls ran: a test-only stand-in for a rejected post-execution card."""
    original = Pipeline.run_batch

    async def halting_batch(self, calls, *, step_id):  # wraps the gated batch; defines no runner
        out = await original(self, calls, step_id=step_id)
        self.halted = "escalated:word_count:mismatch"
        return out

    monkeypatch.setattr(Pipeline, "run_batch", halting_batch)
    script = [make_response(tool_calls=[call(1, "word_count", {"text": "a b"}), call(2, "finish", {"summary": "2"})])]
    result, log = await go(tmp_path, small, script)
    assert result.status == "halted" and result.final_text is None
    assert log.events[-1].payload["reason"] == "escalated:word_count:mismatch"
    rows = {(r["name"], r["origin"], r["is_error"]) for r in results(log)}
    assert ("finish", "harness", True) in rows and ("word_count", "dispatched", False) in rows
    finish = [e.payload for e in log.events if e.kind == "decision.made" and e.payload.get("tool") == "finish"
              and e.payload.get("effective") == "Deny"]
    assert [d["reason"] for d in finish] == ["terminal_not_alone"]


async def test_failed_terminal_call_ends_nothing(tmp_path, small):
    """A finish whose arguments the tool rejects is an is_error result: the run goes on (fail closed)."""
    script = [make_response(tool_calls=[call(1, "finish", {"summary": 7})]),
              make_response(tool_calls=[call(1, "finish", {"summary": "done"})])]
    result, log = await go(tmp_path, small, script)
    assert result.status == "completed" and result.final_text == "done" and result.steps == 2
    assert [r["is_error"] for r in results(log)] == [True, False]


async def test_search_tools_runs_on_the_local_route(tmp_path, small):
    script = [make_response(tool_calls=[call(1, "search_tools", {"query": "count words"})]),
              make_response(tool_calls=[call(2, "list_category", {"name": "nope"})]),
              make_response(tool_calls=[call(3, "finish", {"summary": "ok"})])]
    result, log = await go(tmp_path, small, script)
    assert result.status == "completed"
    search, unknown, _ = results(log)
    assert json.loads(search["text"])["tools"][0]["name"] == "word_count" and not search["is_error"]
    assert unknown["is_error"] and "the known categories are: gavel, text" in unknown["text"]


def test_core_on_artifacts_off_serves_core(tmp_path):
    """F19: the registry's gavel tools equal the served set, so core without artifacts builds a Pipeline."""
    principal = Principal(user="u", host="h", elevation="standard", session_id="s")
    p = Pipeline([], EventLog.create(tmp_path / "a"), principal, None, registry=local_registry(core=True))
    assert p.fingerprint()["artifacts"] is False and p.fingerprint()["core_tools"] is True
    assert {e.name for e in p.catalogue if e.category == "gavel"} == set(CORE)
    with pytest.raises(ValueError, match="artifact tools"):  # a gavel tool defined but not served
        Pipeline([], EventLog.create(tmp_path / "b"), principal, None, registry=local_registry(artifacts=True))
    partial = local_registry(core=True)
    del partial.definitions[("gavel", "search_tools")]
    with pytest.raises(ValueError, match="artifact tools"):  # three of the four core tools: refused
        Pipeline([], EventLog.create(tmp_path / "c"), principal, None, registry=partial)


def test_frontier_registry_has_no_core_tools(tmp_path, monkeypatch, capsys):
    """P2: a frontier run (claude-opus) offers no core tool, and its fingerprint has no core_tools key."""
    profile = load_profile("claude-opus")
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: FakeAdapter(profile, [make_response("hi")]))
    assert main(["run", "--profile", "claude-opus", "--runs-dir", str(tmp_path), "say hi"]) == 0
    capsys.readouterr()
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events = read_events(run_dir / "events.jsonl")[0]
    (gavel,) = [e.payload for e in events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == "gavel"]
    assert sorted(t["name"] for t in gavel["tools"]) == ["grep_artifact", "read_artifact"]
    assert "core_tools" not in events[0].payload["fingerprint"]["config"]["port"]


class Stub(Server):
    """A read-only WAM fake (impl wam): lists the pinned read tools, answers every call."""

    def __init__(self) -> None:
        tools = [Tool(name=d.name, description=d.description, input_schema=d.input_schema)
                 for d in load_pinned_definitions(WAM, "wam").values() if d.name in {"services_list", "config_get"}]

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=tools)

        async def on_call_tool(ctx, params):
            return CallToolResult(content=[TextContent(type="text", text="{}")])

        super().__init__(WAM, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def test_small_profile_refused_on_read_only_host(tmp_path, small, monkeypatch):
    """P8: Lock 4 holds. Lock 1 hides the core tools in read-only host mode, so a small profile would run with no
    finish and no escape hatch; the run halts at startup naming them instead (the allowlist is M6b's call)."""
    monkeypatch.setattr(windows_host, "is_elevated", lambda: False)
    spec = ServerSpec(name=WAM, impl="wam", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=5, inproc=Stub())
    registry = local_registry([spec], artifacts=True, core=True)
    registry.set_definitions("toy", [], impl="local")
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(registry, servers=[spec])
    adapter = FakeAdapter(small, [])
    p = Pipeline(required_interceptors(registry, Budgets(tokens=10**6), BudgetState(), ex), log,
                 Principal(user="u", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
                 artifacts=True, registry=registry, servers=[spec], adapter=adapter, executor=ex)
    try:
        result = await run("t", profile=small, port=p, log=log, principal="u", budgets=Budgets(tokens=10**6),
                           budget_state=BudgetState())
    finally:
        log.close()
    assert result.status == "halted" and result.steps == 0 and adapter.requests == []
    assert log.events[-1].payload["reason"] == "read_only_host:escalate,finish,list_category,search_tools"
    assert registry.read_only_host and not set(CORE) & set(registry.visible())  # Lock 1 hid them too

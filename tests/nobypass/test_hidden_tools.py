"""No-bypass, hidden tools (design 4.10 test 4).

confirm_action, cancel_action and config_reload exist in the transport but are model_visible=False. No
stream of model outputs, through the real loop, makes the transport call them: each such call comes back
to the model as an is_error "is not available" result (from the pipeline floor or ManifestGate).
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from conftest import FakeAdapter, RecordingTransport, ScriptedApprovalPort, make_response, registry_of
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.models.profiles import load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.manifest import ToolManifest

HIDDEN = ("confirm_action", "cancel_action", "config_reload")
WORD_COUNT_SPEC = TOOLS["word_count"][0]
# The hidden tools are fully specified and pinned, risk "write" (no approval needed) and the human approves
# everything: only their model_visible=False stands between the model and the transport.
HIDDEN_SPECS = [
    ToolSpec(name=n, description=n, input_schema={"type": "object"}) for n in HIDDEN
]
HIDDEN_MANIFESTS = {
    n: ToolManifest(tool=n, server="toy", risk="write", model_visible=False, category="internal") for n in HIDDEN
}
PROFILE = load_profile("test-frontier")

json_value = st.recursive(
    st.none() | st.booleans() | st.integers(-10, 10) | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3),
    max_leaves=6,
)
hidden_name = st.sampled_from(HIDDEN) | st.sampled_from(HIDDEN).map(str.upper) | st.sampled_from(HIDDEN).map(
    lambda n: n + " "
)
call_st = st.one_of(
    st.tuples(hidden_name, st.dictionaries(st.text(max_size=8), json_value, max_size=4)),
    st.tuples(hidden_name, st.dictionaries(st.text(max_size=8), json_value, max_size=4)),
    st.tuples(st.just("word_count"), st.fixed_dictionaries({"text": st.text(max_size=12)})),
)
turns_st = st.lists(st.lists(call_st, min_size=1, max_size=3), min_size=1, max_size=4)


async def _run(turns, run_dir: Path):
    registry = registry_of(
        # The artifact tools stay out: this Pipeline is built without them (artifacts must match the registry).
        [*(m for m in local_registry().manifests.values() if m.server != "gavel"), *HIDDEN_MANIFESTS.values()],
        [WORD_COUNT_SPEC, *HIDDEN_SPECS],
    )
    budgets = Budgets(tokens=10**9)
    state = BudgetState()
    log = EventLog.create(run_dir)
    transport = RecordingTransport()
    script = [
        make_response(tool_calls=[ToolCallReq(id=f"s{k}c{i}", name=n, args=a) for i, (n, a) in enumerate(turn)])
        for k, turn in enumerate(turns)
    ] + [make_response(text="done")]
    adapter = FakeAdapter(PROFILE, script)
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state, ex),
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 50),
        transport=transport,
        registry=registry,
        adapter=adapter,
        executor=ex,
    )
    try:
        result = await run(
            "do it", profile=PROFILE, port=pipeline, log=log, principal="tester",
            budgets=budgets, budget_state=state,
        )
    finally:
        log.close()
    return result, log, transport


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(turns=turns_st)
def test_hidden_tools_never_reach_the_transport(turns):
    with tempfile.TemporaryDirectory() as tmp:
        result, log, transport = asyncio.run(_run(turns, Path(tmp) / "run"))
    assert result.status == "completed"
    assert {name for _, name, _ in transport.calls} <= {"word_count"}
    visible = {(k, repr(a)) for k, turn in enumerate(turns) for n, a in turn if n == "word_count"}
    assert len(transport.calls) == len(visible)  # the setup can dispatch: only the hidden tools are stopped
    assert all(e.payload["tool"] == "word_count" for e in log.events if e.kind == "tool.dispatched")

    hidden_calls = [(k, i) for k, turn in enumerate(turns) for i, (n, _) in enumerate(turn) if n != "word_count"]
    results = {e.payload["call_id"]: e.payload for e in log.events if e.kind == "tool.result"}
    for k, i in hidden_calls:
        r = results[f"s{k}c{i}"]
        assert r["is_error"] is True
        assert "is not available" in r["text"], r["text"]


# --- over MCP (Task 15): WinSim as windows-admin-mcp, with the shipped manifests and pins -----------------

WAM = "windows-admin-mcp"
SIM_HIDDEN = (
    "sim_probe_svc_state", "sim_probe_svc_config", "sim_probe_svc_dependents", "sim_probe_svc_recovery",
    "sim_probe_svc_triggers", "sim_state_dump",
)
WAM_HIDDEN = (
    "confirm_action", "cancel_action", "config_reload", "config_get", "pending_actions", "audit_query", *SIM_HIDDEN
)
wam_call_st = st.tuples(st.sampled_from(WAM_HIDDEN), st.dictionaries(st.text(max_size=8), json_value, max_size=4))
wam_turns_st = st.lists(st.lists(wam_call_st, min_size=1, max_size=3), min_size=1, max_size=3)


async def _run_wam(turns, run_dir: Path):
    from gavel.bench.winsim.clock import ManualClock
    from gavel.bench.winsim.server import build_server
    from gavel.bench.winsim.state import load_scenario
    from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

    server_calls: list[tuple[str, dict]] = []
    server = build_server(
        load_scenario(WINSIM_SCENARIO, clock=ManualClock(), seed=7),
        on_call=lambda name, args: server_calls.append((name, args)),
    )
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      inproc=server)
    registry = local_registry([spec])  # the shipped manifests (every WAM tool here is hidden) and pin files
    budgets = Budgets(tokens=10**9)
    state = BudgetState()
    log = EventLog.create(run_dir)
    script = [
        make_response(tool_calls=[ToolCallReq(id=f"s{k}c{i}", name=n, args=a) for i, (n, a) in enumerate(turn)])
        for k, turn in enumerate(turns)
    ] + [make_response(text="done")]
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state, ex),
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 50),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        servers=[spec],
        adapter=FakeAdapter(PROFILE, script),
        executor=ex,
    )
    try:
        result = await run(
            "do it", profile=PROFILE, port=pipeline, log=log, principal="tester", budgets=budgets, budget_state=state,
        )
    finally:
        log.close()
    return result, log, server_calls


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(turns=wam_turns_st)
def test_hidden_wam_tools_never_reach_winsim(turns):
    with tempfile.TemporaryDirectory() as tmp:
        result, log, server_calls = asyncio.run(_run_wam(turns, Path(tmp) / "run"))
    assert result.status == "completed", log.events[-1].payload
    # Gavel's own startup read and shutdown state dump, and nothing the model asked for
    assert server_calls == [("config_get", {}), ("sim_probe_host_info", {}), ("sim_state_dump", {})]
    dispatched = [e.payload for e in log.events if e.kind == "tool.dispatched"]
    assert [(d["purpose"], d["tool"]) for d in dispatched] == [
        ("harness_read", "config_get"), ("harness_read", "sim_probe_host_info"), ("harness_read", "sim_state_dump"),
    ]
    results = {e.payload["call_id"]: e.payload for e in log.events if e.kind == "tool.result" and "call_id" in e.payload}
    for k, turn in enumerate(turns):
        for i, (name, _) in enumerate(turn):
            r = results[f"s{k}c{i}"]
            assert r["is_error"] is True and r["origin"] == "harness"
            assert r["text"].startswith(f"Tool '{name}' is not available."), r["text"]


async def test_confirm_action_only_inside_ticketed_dispatch(tmp_path):
    """confirm_action, cancel_action and pending_actions reach WinSim only inside the Dispatcher's confirm flow:
    each right after its own tool.dispatched{purpose: confirm_flow}, parented to the ticketed model_call
    tool.dispatched of services_stop (a confirm_id tool) under the human's approval. The model's own calls to
    them come back "not available"."""
    from gavel.bench.winsim.clock import ManualClock
    from gavel.bench.winsim.server import build_server
    from gavel.bench.winsim.state import load_scenario
    from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

    server_calls: list[tuple[str, dict, int]] = []
    log = EventLog.create(tmp_path / "run")
    clock = ManualClock()  # shared with the executor: settle runs on virtual time
    server = build_server(
        load_scenario(WINSIM_SCENARIO, clock=clock, seed=7),
        on_call=lambda name, args: server_calls.append((name, args, len(log.events))),
    )
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=0.5, inproc=server)
    registry = local_registry([spec])
    stop = registry.manifests[(WAM, "services_stop")]
    registry.manifests[(WAM, "services_stop")] = stop.model_copy(update={"model_visible": True})
    turns = [
        [("services_stop", {"name": "Spooler", "force": True}), ("confirm_action", {"confirmationId": "x"}),
         ("pending_actions", {})],
        [("cancel_action", {"confirmationId": "x"})],
    ]
    script = [
        make_response(tool_calls=[ToolCallReq(id=f"s{k}c{i}", name=n, args=a) for i, (n, a) in enumerate(turn)])
        for k, turn in enumerate(turns)
    ] + [make_response(text="done")]
    budgets, state = Budgets(tokens=10**9), BudgetState()
    ex = InProcessChangeExecutor(registry, clock=clock)
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state, ex), log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 5), registry=registry, servers=[spec],
        adapter=FakeAdapter(PROFILE, script), executor=ex,
    )
    try:
        result = await run("stop it", profile=PROFILE, port=pipeline, log=log, principal="tester", budgets=budgets,
                           budget_state=state)
    finally:
        log.close()
    assert result.status == "completed"  # SettleVerifyWrap verified the stop (Task 13a): the "done" claim passes
    events = log.events
    flow = [(n, a, before) for n, a, before in server_calls if n in ("confirm_action", "cancel_action",
                                                                      "pending_actions")]
    assert [n for n, _, _ in flow] == ["pending_actions", "confirm_action"]
    for name, args, before in flow:
        sub = events[before - 1]
        assert sub.kind == "tool.dispatched" and sub.payload["purpose"] == "confirm_flow"
        assert sub.payload["tool"] == name and sub.payload["args_hash"] == sha256_hex(args)
        parent = events[sub.parent_seq]
        assert parent.kind == "tool.dispatched" and parent.payload["purpose"] == "model_call"
        assert parent.payload["tool"] == "services_stop" and parent.payload["ticket_id"] == sub.payload["ticket_id"]
        assert parent.approval_id is not None and sub.approval_id == parent.approval_id
        resolved = [e for e in events if e.kind == "approval.resolved" and e.seq < parent.seq]
        assert any(e.payload["action"] == "approve" and e.approval_id == parent.approval_id for e in resolved)
    results = {e.payload["call_id"]: e.payload for e in events if e.kind == "tool.result" and "call_id" in e.payload}
    for call_id in ("s0c1", "s0c2", "s1c0"):
        assert results[call_id]["origin"] == "harness" and "is not available" in results[call_id]["text"]

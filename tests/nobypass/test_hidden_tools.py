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
from gavel.core.budgets import Budgets, BudgetState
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
PROFILE = load_profile("qwen3-8b")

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
        [*local_registry().manifests.values(), *HIDDEN_MANIFESTS.values()], [WORD_COUNT_SPEC, *HIDDEN_SPECS]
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
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state),
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 50),
        transport=transport,
        registry=registry,
        adapter=adapter,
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
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state),
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 50),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        servers=[spec],
        adapter=FakeAdapter(PROFILE, script),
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
    assert server_calls == [("config_get", {}), ("sim_state_dump", {})]
    dispatched = [e.payload for e in log.events if e.kind == "tool.dispatched"]
    assert [(d["purpose"], d["tool"]) for d in dispatched] == [
        ("harness_read", "config_get"), ("harness_read", "sim_state_dump"),
    ]
    results = {e.payload["call_id"]: e.payload for e in log.events if e.kind == "tool.result" and "call_id" in e.payload}
    for k, turn in enumerate(turns):
        for i, (name, _) in enumerate(turn):
            r = results[f"s{k}c{i}"]
            assert r["is_error"] is True and r["origin"] == "harness"
            assert r["text"].startswith(f"Tool '{name}' is not available."), r["text"]

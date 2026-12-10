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

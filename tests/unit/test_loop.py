"""The loop over one governed port (M3a Task 2). The scenario bodies live in
tests/pipeline/test_loop_via_pipeline.py, where they run over both DirectPort and the Pipeline."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from conftest import DirectPort, FakeAdapter, make_response

from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.models.profiles import load_profile
from gavel.tools import toy

CORE = Path(__file__).resolve().parents[2] / "gavel" / "core"
TOY = {"word_count": (toy.WORD_COUNT, toy.word_count)}


def test_word_count():
    assert toy.word_count({"text": "a  b c"}) == {"words": 3}
    assert toy.WORD_COUNT.name == "word_count"
    assert toy.WORD_COUNT.input_schema["required"] == ["text"]


@pytest.fixture
def profile():
    return load_profile("qwen3-8b")


class _NotAPort:
    specs = ()
    halted = None

    async def __call__(self, req, *, step_id):  # no run_batch
        raise AssertionError("must not be called")


async def test_run_rejects_non_governed_port(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    with pytest.raises(TypeError, match="GovernedPort"):
        await run("t", profile=profile, port=_NotAPort(), log=log, principal="tester")
    log.close()
    assert log.events == []


def test_loop_does_not_import_intercept():
    bad = []
    for path in sorted(CORE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            bad += [f"{path.name}:{node.lineno}: {n}" for n in names if n.startswith("gavel.intercept")]
    assert bad == []


class _InterruptingPort(DirectPort):
    async def __call__(self, req, *, step_id):
        raise KeyboardInterrupt


async def test_aclose_called_on_interrupt(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    port = _InterruptingPort(FakeAdapter(profile, []), TOY, log)
    result = await run("t", profile=profile, port=port, log=log, principal="tester")
    log.close()
    assert result.status == "interrupted"
    assert port.closed == 1
    assert log.events[-1].kind == "run.finished"
    assert log.events[-1].payload["status"] == "interrupted"


async def test_aclose_called_once_on_normal_finish(tmp_path, profile):
    log = EventLog.create(tmp_path / "run")
    port = DirectPort(FakeAdapter(profile, [make_response("ok")]), TOY, log)
    result = await run("t", profile=profile, port=port, log=log, principal="tester")
    log.close()
    assert result.status == "completed" and port.closed == 1


async def test_event_order_unchanged(tmp_path, profile):
    from conftest import ScriptedApprovalPort

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.bundle import required_interceptors
    from gavel.intercept.contract import Principal
    from gavel.intercept.pipeline import Pipeline
    from gavel.tools import MANIFESTS, TOOLS

    specs = [s for s, _ in TOOLS.values()]
    budgets, state = Budgets(tokens=10**9), BudgetState()
    log = EventLog.create(tmp_path / "run")
    pipeline = Pipeline(
        required_interceptors(MANIFESTS, specs, budgets, state),
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={n: f for n, (_, f) in TOOLS.items()},
        manifests=MANIFESTS,
        specs=specs,
        adapter=FakeAdapter(profile, [make_response("ok")]),
    )
    await run("t", profile=profile, port=pipeline, log=log, principal="tester", budgets=budgets, budget_state=state)
    log.close()
    kinds = [e.kind for e in log.events]
    assert kinds[:3] == ["run.started", "prompt.pinned", "tools.listed"]
    # whatever agent_startup gates decide is logged between tools.listed and the first loop event
    between = log.events[3 : kinds.index("input.received")]
    assert all(e.kind == "decision.made" and e.payload["hook"] == "gavel.agent_startup" for e in between)

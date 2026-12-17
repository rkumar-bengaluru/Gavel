"""The loop over one governed port (M3a Task 2). The scenario bodies live in
tests/pipeline/test_loop_via_pipeline.py, where they run over both DirectPort and the Pipeline."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest
from conftest import DirectPort, FakeAdapter, make_response

from gavel.change.executor import InProcessChangeExecutor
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
    return load_profile("test-frontier")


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


class _StartupGate:
    from gavel.intercept.contract import Hook, Kind

    id = "startup-probe"
    kind = Kind.GATE
    version = "1"
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 50
    hooks = frozenset({Hook.AGENT_STARTUP})

    async def evaluate(self, ctx):
        from gavel.intercept.contract import Allow

        return Allow()


async def test_event_order_unchanged(tmp_path, profile):
    from conftest import ScriptedApprovalPort

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.bundle import required_interceptors
    from gavel.intercept.contract import Hook, Principal
    from gavel.intercept.pipeline import Pipeline
    from gavel.tools import TOOLS, local_registry

    registry = local_registry()
    budgets, state = Budgets(tokens=10**9), BudgetState()
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), _StartupGate()],
        log,
        Principal(user="tester", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={n: f for n, (_, f) in TOOLS.items()},
        registry=registry,
        adapter=FakeAdapter(profile, [make_response("ok")]),
        executor=ex,
    )
    await run("t", profile=profile, port=pipeline, log=log, principal="tester", budgets=budgets, budget_state=state)
    log.close()
    kinds = [e.kind for e in log.events]
    assert kinds[:4] == ["run.started", "prompt.pinned", "manifest.loaded", "tools.listed"]
    between = log.events[4 : kinds.index("input.received")]
    assert between, "the agent_startup gate must have recorded a decision"
    assert all(e.kind == "decision.made" and e.payload["hook"] == Hook.AGENT_STARTUP.value for e in between)


class _InputInterrupt(DirectPort):
    async def input(self, task):
        raise KeyboardInterrupt


class _StartupInterrupt(DirectPort):
    async def agent_startup(self):
        raise asyncio.CancelledError


@pytest.mark.parametrize("cls", [_InputInterrupt, _StartupInterrupt])
async def test_interrupt_during_startup_seals_the_log(tmp_path, profile, cls):
    log = EventLog.create(tmp_path / "run")
    port = cls(FakeAdapter(profile, []), TOY, log)
    result = await run("t", profile=profile, port=port, log=log, principal="tester")
    log.close()
    assert result.status == "interrupted"
    assert log.events[-1].kind == "run.finished" and log.events[-1].payload["status"] == "interrupted"
    assert port.closed == 1


class _BadClose(DirectPort):
    async def aclose(self):
        raise RuntimeError("pipe stuck")


async def test_aclose_failure_is_visible_and_keeps_result(tmp_path, profile, capsys):
    log = EventLog.create(tmp_path / "run")
    port = _BadClose(FakeAdapter(profile, [make_response("ok")]), TOY, log)
    result = await run("t", profile=profile, port=port, log=log, principal="tester")
    log.close()
    assert result.status == "completed"
    assert "warning: port release failed: RuntimeError: pipe stuck" in capsys.readouterr().err


class _HaltThenBadShutdown(DirectPort):
    async def loop_tick(self, state):
        from gavel.core.ports import Stop

        return Stop("stuck")

    async def agent_shutdown(self):
        raise RuntimeError("shutdown broke")


async def test_shutdown_failure_keeps_halt_reason(tmp_path, profile):
    """Carryover: a failing agent_shutdown no longer overwrites the halt; it is added as shutdown_error."""
    log = EventLog.create(tmp_path / "run")
    port = _HaltThenBadShutdown(FakeAdapter(profile, []), TOY, log)
    result = await run("t", profile=profile, port=port, log=log, principal="tester")
    log.close()
    assert result.status == "halted"
    finished = log.events[-1]
    assert finished.kind == "run.finished"
    assert finished.payload["status"] == "halted"
    assert finished.payload["reason"] == "stuck"
    assert finished.payload["shutdown_error"] == "RuntimeError: shutdown broke"
    assert "error" not in finished.payload
    assert port.closed == 1

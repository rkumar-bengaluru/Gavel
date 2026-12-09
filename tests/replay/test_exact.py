from __future__ import annotations

import asyncio
import dataclasses

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ModelRefused, ModelUnavailable, ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import FidelityReport, ReplayDivergence, replay_exact
from gavel.tools import MANIFESTS, TOOLS


def record(run_dir, final=None, budgets=None, status="completed"):
    """Record a run through the default Pipeline, as `gavel run` does."""
    profile = load_profile("qwen3-8b")
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), final or make_response("three words")])
    budgets = budgets or Budgets(tokens=profile.token_budget)
    state = BudgetState()
    specs = [spec for spec, _ in TOOLS.values()]
    pipeline = Pipeline(
        required_interceptors(MANIFESTS, specs, budgets, state),
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        manifests=MANIFESTS,
        specs=specs,
        adapter=adapter,
    )
    result = asyncio.run(
        run(
            "count",
            profile=profile,
            model=pipeline,
            tools=pipeline,
            log=log,
            principal="user:t",
            extra_fingerprint={"profile_name": "qwen3-8b"},
            budgets=budgets,
            budget_state=state,
        )
    )
    assert result.status == status
    log.close()
    return run_dir


def test_replay_zero_calls(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")

    def boom(*a, **k):
        raise AssertionError("live call during replay")

    monkeypatch.setattr("gavel.models.factory.make_adapter", boom)
    monkeypatch.setattr("gavel.cli.run.make_adapter", boom, raising=False)
    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], boom))
    monkeypatch.setattr(FakeAdapter, "complete", boom)
    report = replay_exact(run_dir, tmp_path / "out")
    assert isinstance(report, FidelityReport)
    assert report.equal is True, report.first_diff
    assert report.first_diff is None
    assert report.events > 10


def test_replay_detects_render_change(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")
    from gavel.core import loop

    real = loop.render

    def changed(*a, **k):
        r = real(*a, **k)
        req = r.request.model_copy(update={"system": r.request.system + " "})
        return dataclasses.replace(r, request=req)

    monkeypatch.setattr(loop, "render", changed)
    with pytest.raises(ReplayDivergence) as ei:
        replay_exact(run_dir, tmp_path / "out")
    assert ei.value.step == 1


@pytest.mark.parametrize(
    ("final", "status"),
    [
        (ModelUnavailable("ollama down: 503"), "errored"),
        (ModelRefused("no"), "refused"),
        (KeyboardInterrupt(), "interrupted"),
    ],
)
def test_replay_run_ending_in_model_call(tmp_path, final, status):
    run_dir = record(tmp_path / "RUN1", final=final, status=status)
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_replay_budget_wall_not_replayable(tmp_path):
    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=10**9, wall_s=0), status="budget_exhausted")
    with pytest.raises(ReplayDivergence, match="not exactly replayable"):
        replay_exact(run_dir, tmp_path / "out")

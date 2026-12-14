from __future__ import annotations

from test_exact import record

from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.replay.source import prepare


def _config(run_dir):
    return read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]["config"]


def test_call_task_budget_steps_replays_equal(tmp_path):  # F3a: a one-step `call` task
    tokens = load_profile("qwen3-8b").token_budget
    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=tokens, steps=1), status="budget_exhausted")
    events = read_events(run_dir / "events.jsonl")[0]
    assert events[-1].payload["reason"] == "budget:steps"
    assert _config(run_dir)["budgets"] == {"steps": 1, "tokens": tokens, "parse_failures": 3}
    src = prepare(run_dir)
    assert (src.budgets.steps, src.budgets.tokens) == (1, tokens) and src.budgets.wall_s == float("inf")
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_default_budgets_not_recorded(tmp_path):  # old fingerprints hold
    run_dir = record(tmp_path / "RUN1")
    assert "budgets" not in _config(run_dir)
    assert prepare(run_dir).budgets == Budgets(tokens=load_profile("qwen3-8b").token_budget, wall_s=float("inf"))

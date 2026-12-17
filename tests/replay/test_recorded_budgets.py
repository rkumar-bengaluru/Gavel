from __future__ import annotations

from test_exact import record

from gavel.core.budgets import Budgets, BudgetState, budgets_record
from gavel.core.events import read_events
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.replay.source import prepare


def _config(run_dir):
    return read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]["config"]


def test_call_task_budget_steps_replays_equal(tmp_path):  # F3a: a one-step `call` task
    tokens = load_profile("test-frontier").token_budget
    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=tokens, steps=1), status="budget_exhausted")
    events = read_events(run_dir / "events.jsonl")[0]
    assert events[-1].payload["reason"] == "budget:steps"
    assert _config(run_dir)["budgets"] == {"steps": 1, "tokens": tokens, "parse_failures": 3}
    src = prepare(run_dir)
    assert (src.budgets.steps, src.budgets.tokens, src.budgets.wall_s) == (1, tokens, Budgets(tokens=1).wall_s)
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_default_budgets_not_recorded(tmp_path):  # old fingerprints hold
    run_dir = record(tmp_path / "RUN1")
    assert "budgets" not in _config(run_dir)
    assert prepare(run_dir).budgets == Budgets(tokens=load_profile("test-frontier").token_budget)  # never enforced in replay


def test_wall_budget_recorded_only_off_its_default():  # I2: frontier fingerprints keep their keys
    t = 1000
    assert budgets_record(Budgets(tokens=t), t) == {}
    unbounded = budgets_record(Budgets(tokens=t, wall_s=float("inf")), t)
    assert unbounded == {"budgets": {"steps": 30, "tokens": t, "parse_failures": 3, "wall_s": None}}
    assert budgets_record(Budgets(tokens=t, wall_s=3600), t)["budgets"]["wall_s"] == 3600


def test_replay_never_enforces_the_wall_budget():
    """Replay rebuilds the recorded wall_s for the fingerprint, and its BudgetState never reads the clock."""
    live, replay = BudgetState(), BudgetState(wall_clock=False)
    live.started -= 10.0
    replay.started -= 10.0
    assert live.exceeded(Budgets(tokens=10, wall_s=1)) == "budget:wall"
    assert replay.exceeded(Budgets(tokens=10, wall_s=1)) is None

"""The MDE at the planned k (F11): sd(k) = sqrt(sd_between^2 + sd_within^2 / k), then mde_tasks."""

from __future__ import annotations

import math
import statistics
from math import sqrt

import pytest

from gavel.bench.stats import mde_tasks
from gavel.study.power import Pilot, estimate_pilot, prereg_mdes, sd_at_k


def test_mde_at_planned_k():
    assert sd_at_k(0.2, 0.3, 5) == pytest.approx(sqrt(0.04 + 0.018))  # 0.09 / 5 = 0.018
    pilot = Pilot(0.2, 0.3, 3, 0.25, 0.4)
    primary, _ = prereg_mdes(40, pilot, 5, 0.05, 0.8)
    assert primary == pytest.approx(mde_tasks(40, sqrt(0.04 + 0.018), 0.05, 0.8))  # the planned k, not the pilot's 3
    assert primary != pytest.approx(mde_tasks(40, sd_at_k(0.2, 0.3, 3), 0.05, 0.8))
    assert prereg_mdes(40, pilot, 50, 0.05, 0.8)[0] < primary  # more repeats shrink only the within part


def test_interaction_mde_larger():
    primary, interaction = prereg_mdes(40, Pilot(0.2, 0.3, 3, 0.25, 0.4), 5, 0.05, 0.8)
    assert interaction > primary  # four cells vary more than two
    assert interaction == pytest.approx(mde_tasks(40, sd_at_k(0.25, 0.4, 5), 0.05, 0.8))


def test_interaction_mde_uses_its_own_pair():
    base = prereg_mdes(40, Pilot(0.2, 0.3, 3, 0.25, 0.4), 5, 0.05, 0.8)
    moved = prereg_mdes(40, Pilot(0.2, 0.3, 3, 0.35, 0.4), 5, 0.05, 0.8)
    assert moved[0] == base[0] and moved[1] > base[1]  # only the interaction pair moved
    other = prereg_mdes(40, Pilot(0.3, 0.3, 3, 0.25, 0.4), 5, 0.05, 0.8)
    assert other[0] > base[0] and other[1] == base[1]


def test_bad_inputs_refused():
    for bad in ((0.2, 0.3, 0), (-0.1, 0.3, 5), (0.2, float("nan"), 5)):
        with pytest.raises(ValueError):
            sd_at_k(*bad)
    with pytest.raises(ValueError):
        prereg_mdes(0, Pilot(0.2, 0.3, 3, 0.25, 0.4), 5, 0.05, 0.8)


def rows_from(spec: dict) -> list[dict]:
    """{task: {arm: [success per seed]}} -> results rows."""
    return [{"arm": arm, "task_id": t, "seed": i, "success": bool(v)}
            for t, arms in spec.items() for arm, vals in arms.items() for i, v in enumerate(vals)]


def test_estimate_pilot_decomposes_variance():
    est = estimate_pilot(rows_from({"t1": {"A": [1, 1], "D": [1, 0]}, "t2": {"A": [0, 0], "D": [1, 1]}}), "D-A")
    assert est["k"] == 2 and est["sd_within"] == 0.5
    assert est["sd_between"] == 1.0 and est["between_raw"] == 1.0


def test_estimate_pilot_uses_harmonic_mean_when_unbalanced():
    est = estimate_pilot(rows_from({"t1": {"A": [1, 1, 0], "D": [1, 0, 0]}, "t2": {"A": [0, 0], "D": [1, 1]}}), "D-A")
    assert est["k"] == 2
    d1 = [0, -1, 0]
    within = math.sqrt(sum((x - statistics.mean(d1)) ** 2 for x in d1) / 3)
    raw = statistics.variance([statistics.mean(d1), 1.0]) - within**2 / 2.4
    assert est["between_raw"] == round(raw, 6)
    assert est["sd_between_int"] is None and est["sd_within_int"] is None


def test_estimate_pilot_truncates_negative_between_variance_but_reports_raw():
    est = estimate_pilot(rows_from({"t1": {"A": [1, 0], "D": [0, 1]}, "t2": {"A": [1, 0], "D": [0, 1]}}), "D-A")
    assert est["sd_between"] == 0.0 and est["between_raw"] < 0


def test_estimate_pilot_interaction_over_four_arms():
    cell = {"A": [0, 0], "B": [1, 0], "C": [0, 1], "D": [1, 1]}
    other = {"A": [1, 1], "B": [0, 0], "C": [0, 0], "D": [0, 0]}
    est = estimate_pilot(rows_from({"t1": cell, "t2": other}), "D-A")
    # interaction per seed: t1 = [(1-0)-(1-0), (1-1)-(0-0)] = [0, 0]; t2 = [1, 1]
    assert est["sd_within_int"] == 0.0 and est["sd_between_int"] is not None
    assert est["between_raw_int"] == 0.5


def test_estimate_pilot_needs_two_tasks():
    with pytest.raises(ValueError, match="2 tasks"):
        estimate_pilot(rows_from({"t1": {"A": [1, 1], "D": [1, 0]}}), "D-A")


def test_estimate_pilot_harmonic_mean_with_a_one_seed_task():
    """T1b: a task with n_t = 1 adds nothing within (no df) but weighs in h = 2 / (1/3 + 1/1) = 1.5, and k is 1."""
    est = estimate_pilot(rows_from({"t1": {"A": [1, 1, 0], "D": [1, 0, 0]}, "t2": {"A": [0], "D": [1]}}), "D-A")
    d1 = [0, -1, 0]
    within = math.sqrt(sum((x - statistics.mean(d1)) ** 2 for x in d1) / 2)
    raw = statistics.variance([statistics.mean(d1), 1.0]) - within**2 / 1.5
    assert est["k"] == 1 and est["sd_within"] == round(within, 6)
    assert est["between_raw"] == round(raw, 6) and est["sd_between"] == round(math.sqrt(max(0.0, raw)), 6)

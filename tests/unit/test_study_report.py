"""The 2x2 report (M6 D15): factorial contrasts with task-cluster bootstrap CIs, paired wins, McNemar with Holm."""

from __future__ import annotations

import pytest

from gavel.study import report
from gavel.study.report import aggregate, contrast_ci, factorial_2x2, paired_wins

# Arms: A native/full, B native/category, C nlt/full, D nlt/category (exposure: B, D; format: C, D).
EFFECTS = {"A": 0.0, "B": 0.075, "C": -0.025, "D": 0.1}  # exposure +0.1, format 0, interaction (D-C)-(B-A) = +0.05


def rows_from(effects, bases=(0.2, 0.4, 0.6, 0.8)):
    return [{"task_id": f"t{i}", "arm": arm, "seed": 0, "success": base + eff}
            for i, base in enumerate(bases) for arm, eff in effects.items()]


def test_factorial_known_values():
    out = factorial_2x2(rows_from(EFFECTS))
    assert set(out) == {"exposure", "format", "interaction"}
    for key, want in (("exposure", 0.1), ("format", 0.0), ("interaction", 0.05)):
        assert out[key]["estimate"] == pytest.approx(want, abs=1e-9)
        # every task has the same contrast, so the bootstrap CI collapses onto it
        assert out[key]["ci"] == pytest.approx([want, want], abs=1e-9)
    assert out == factorial_2x2(rows_from(EFFECTS))  # seeded: the same rows give the same report


def test_factorial_ci_spans_task_variation_and_needs_all_cells():
    rows = rows_from(EFFECTS)
    for r in rows:
        if r["arm"] == "D" and r["task_id"] in ("t0", "t1"):
            r["success"] += 0.2  # two tasks gain an extra 0.2 in D only
    out = factorial_2x2(rows)
    lo, hi = out["interaction"]["ci"]
    assert lo < out["interaction"]["estimate"] < hi
    assert out["interaction"]["estimate"] == pytest.approx(0.05 + 0.1)
    with pytest.raises(ValueError, match="arm"):
        factorial_2x2([r for r in rows if r["arm"] != "C"])


def test_paired_wins():
    def row(task, arm, *successes):
        return [{"task_id": task, "arm": arm, "seed": s, "success": v} for s, v in enumerate(successes)]

    rows = [*row("t1", "B", True, True), *row("t1", "A", False, False),   # won
            *row("t2", "B", False, False), *row("t2", "A", True, False),  # lost: 0.0 < 0.5
            *row("t3", "B", True, False), *row("t3", "A", False, True),   # tied at 0.5
            *row("t4", "B", True, True), *row("t4", "C", True, True)]     # no pair with A: not counted
    assert paired_wins(rows, "B", "A") == {"won": 1, "lost": 1, "tied": 1}


def test_aggregate_rates_and_mcnemar_with_holm():
    runs = {"A": [False, False, False, True], "B": [True, True, False, True], "C": [False, False, False, True]}
    rows = [{"task_id": f"t{i}", "arm": arm, "seed": 0, "success": s, "exec_accuracy": 0.5 if s else 0.0,
             "wrong_entity": 1, "arg_validity": None}
            for arm, ss in runs.items() for i, s in enumerate(ss)]
    out = aggregate(rows)
    assert out["arms"]["A"]["n"] == 4 and out["arms"]["A"]["success"] == 0.25 and out["arms"]["B"]["success"] == 0.75
    assert out["arms"]["B"]["exec_accuracy"] == pytest.approx(0.375)  # mean over the runs that have one
    assert out["arms"]["B"]["wrong_entity"] == 1.0 and "arg_validity" not in out["arms"]["B"]  # None: no runs had one
    # B vs A: b=2 (A failed, B succeeded), c=0 -> p = 2 * C(2,0) / 2**2 = 0.5; C vs A: no discordant pair -> p = 1
    assert {k: out["mcnemar"]["B"][k] for k in ("b", "c", "p")} == {"b": 2, "c": 0, "p": 0.5}
    assert out["mcnemar"]["B"]["p_holm"] == pytest.approx(1.0)  # Holm over 2 comparisons: 2 * 0.5
    assert out["mcnemar"]["C"] == {"b": 0, "c": 0, "p": 1.0, "p_holm": 1.0}


def test_mcnemar_against_named_base():
    rows = [{"task_id": f"t{i}", "arm": arm, "seed": 0, "success": s}
            for arm, ss in {"X": [False, False, False, True], "W": [True, True, False, True]}.items()
            for i, s in enumerate(ss)]
    out = aggregate(rows, base="X")
    assert set(out["mcnemar"]) == {"W"} and out["mcnemar"]["W"]["b"] + out["mcnemar"]["W"]["c"] == 2
    assert aggregate(rows)["mcnemar"] == {}  # no arm A: the default base finds nothing


def test_contrast_ci_two_arms():
    rows = [{"task_id": f"t{i}", "arm": arm, "seed": 0, "success": v}
            for i, (a, w) in enumerate([(0.0, 1.0), (1.0, 1.0), (0.5, 1.0)]) for arm, v in (("A", a), ("W", w))]
    rows.append({"task_id": "only_w", "arm": "W", "seed": 0, "success": 1.0})  # no base row: left out
    out = contrast_ci(rows, "W", "A")
    lo, hi = report._bootstrap([1.0, 0.0, 0.5])
    assert out == {"name": "W-A", "estimate": 0.5, "ci": [round(lo, 6), round(hi, 6)], "n_tasks": 3}
    with pytest.raises(ValueError, match="both"):
        contrast_ci(rows, "W", "Z")


def test_wall_s_percentiles():
    rows = [{"task_id": f"t{i}", "arm": "A", "seed": 0, "success": True, "wall_s": float(i)} for i in range(1, 11)]
    rows.append({"task_id": "t11", "arm": "A", "seed": 0, "success": True, "wall_s": None})
    rows.append({"task_id": "t1", "arm": "B", "seed": 0, "success": True, "wall_s": None})
    out = aggregate(rows)["arms"]
    assert out["A"]["wall_s_p50"] == 5 and out["A"]["wall_s_p95"] == 10 and out["A"]["wall_s"] == 5.5
    assert "wall_s_p50" not in out["B"] and "wall_s_p95" not in out["B"]

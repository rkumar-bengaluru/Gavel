"""gavel/bench/stats.py, the STFR copy (F24): hand-computed known values. STFR has no stats test file to copy."""

from __future__ import annotations

from math import sqrt

import pytest

from gavel.bench import stats

Z_975, Z_80 = 1.959964, 0.841621  # standard normal quantiles (alpha 0.05 two-sided, power 0.8)


def test_stats_known_values():
    # McNemar exact, b=8 c=2: n=10, 2 * (C(10,0) + C(10,1) + C(10,2)) / 2**10 = 2 * 56 / 1024
    assert stats.mcnemar_exact(8, 2) == pytest.approx(0.109375)
    assert stats.mcnemar_exact(0, 0) == 1.0 and stats.mcnemar_exact(5, 5) == 1.0  # capped at 1
    # Holm: sorted a .01, c .03, b .04 -> 3*.01, 2*.03, 1*.04 made monotone by the running maximum
    adj = stats.holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert adj == pytest.approx({"a": 0.03, "c": 0.06, "b": 0.06})
    # closed form: (z_{1-alpha/2} + z_power) * sd / sqrt(n)
    assert stats.mde_tasks(40, 0.2, 0.05, 0.8) == pytest.approx((Z_975 + Z_80) * 0.2 / sqrt(40), abs=1e-6)
    assert stats.mde_tasks(40, 0.2, 0.05, 0.8) == pytest.approx(0.088592, abs=1e-5)
    assert stats.mde_paired(100, 0.25) == pytest.approx((Z_975 + Z_80) * 0.05, abs=1e-6)


def test_paired_counts_and_bootstrap_on_a_constant_difference():
    assert stats.paired_counts([False, False, True, True], [True, True, True, False]) == (2, 1)
    rows = [{"task_id": t, "arm": a, "success": s} for t in "xyz" for a, s in (("A", False), ("B", True))]
    assert stats.cluster_bootstrap_diff(rows, "B", "A", n=200, seed=0) == (1.0, 1.0, 1.0)
    assert stats.permutation_p([{"task_id": "x", "arm": a, "success": True} for a in "AB"], "B", "A") == 1.0
    with pytest.raises(ValueError, match="no paired rows"):
        stats.cluster_bootstrap_diff(rows, "B", "C")

"""The MDE at the planned k (F11): sd(k) = sqrt(sd_between^2 + sd_within^2 / k), then mde_tasks."""

from __future__ import annotations

from math import sqrt

import pytest

from gavel.bench.stats import mde_tasks
from gavel.study.power import Pilot, prereg_mdes, sd_at_k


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

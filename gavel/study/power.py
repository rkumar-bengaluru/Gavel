"""The minimum detectable effect at the planned k (M6 D15, F11).

The pilot records the between-task and within-task standard deviation of the per-run difference of two cells. A task's
mean difference over k repeats then has variance sd_between^2 + sd_within^2 / k, so the MDE is taken at the prereg's k,
not the pilot's. The interaction (D - C) - (B - A) has its own pair, estimated the same way from the four-cell per-task
difference (F11), so its MDE comes from that pair, not from a shortcut on the primary's."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite, sqrt

from gavel.bench.stats import mde_tasks


@dataclass(frozen=True)
class Pilot:
    sd_between: float  # sd across tasks of a task's mean per-run difference
    sd_within: float  # sd across repeats of one task's per-run difference
    k: int  # the repeats per cell the pilot ran (recorded; the MDE is taken at the prereg's k)
    sd_between_int: float  # the same two, of the interaction's four-cell per-run difference (D - C) - (B - A)
    sd_within_int: float


def sd_at_k(sd_between: float, sd_within: float, k: int) -> float:
    """sqrt(sd_between^2 + sd_within^2 / k), the sd of a task's mean difference over k repeats."""
    if type(k) is not int or k < 1:
        raise ValueError(f"k must be a positive integer, not {k!r}")
    for sd in (sd_between, sd_within):
        if not isfinite(sd) or sd < 0:
            raise ValueError(f"a standard deviation must be finite and not negative, not {sd!r}")
    return sqrt(sd_between**2 + sd_within**2 / k)


def prereg_mdes(n_tasks: int, pilot: Pilot, k: int, alpha: float, power: float) -> tuple[float, float]:
    """(primary, interaction): the smallest mean per-task difference detectable over n_tasks at the planned k."""
    if type(n_tasks) is not int or n_tasks < 1:
        raise ValueError(f"n_tasks must be a positive integer, not {n_tasks!r}")
    sd = sd_at_k(pilot.sd_between, pilot.sd_within, k)
    return mde_tasks(n_tasks, sd, alpha, power), mde_tasks(n_tasks, sd_at_k(pilot.sd_between_int, pilot.sd_within_int, k), alpha, power)

"""The minimum detectable effect at the planned k (M6 D15, F11).

The pilot records the between-task and within-task standard deviation of the per-run difference of two cells. A task's
mean difference over k repeats then has variance sd_between^2 + sd_within^2 / k, so the MDE is taken at the prereg's k,
not the pilot's. The interaction (D - C) - (B - A) has its own pair, estimated the same way from the four-cell per-task
difference (F11), so its MDE comes from that pair, not from a shortcut on the primary's."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite, sqrt
from statistics import mean, variance
from typing import Any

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


PLACES = 6
_INTERACTION_ARMS = ("A", "B", "C", "D")


def _decompose(diffs: Mapping[str, list[float]]) -> dict[str, float | int]:
    """D2: from a per-task list of per-seed differences, the pooled within-task sd, the between-task sd (the spread of
    task means that repeat noise does not explain, at the harmonic mean h of the per-task counts), k (the smallest
    count) and the untruncated between variance. ValueError when the data cannot give them."""
    if len(diffs) < 2:
        raise ValueError("a pilot estimate needs at least 2 tasks")
    ss = sum(sum((x - mean(v)) ** 2 for x in v) for v in diffs.values() if len(v) >= 2)
    df = sum(len(v) - 1 for v in diffs.values() if len(v) >= 2)
    if df == 0:
        raise ValueError("a pilot estimate needs at least 2 paired seeds in some task")
    within = sqrt(ss / df)
    h = len(diffs) / sum(1 / len(v) for v in diffs.values())
    raw = variance([mean(v) for v in diffs.values()]) - within**2 / h
    return {"sd_between": sqrt(max(0.0, raw)), "sd_within": within, "k": min(len(v) for v in diffs.values()),
            "between_raw": raw}


def estimate_pilot(rows: Sequence[Mapping[str, Any]], contrast: str) -> dict[str, float | int | None]:
    """D2: the pilot block for `contrast` ('X-Y') from a results' rows, per (task, seed) run in both arms, and the same
    pair for the interaction (D - C) - (B - A) over the (task, seed) cells present in all four arms (None when an arm
    of A to D is missing). `between_raw` and `between_raw_int` are printed, never pasted."""
    x, _, y = contrast.partition("-")
    cell: dict[tuple[str, int], dict[str, float]] = defaultdict(dict)
    for r in rows:
        cell[(r["task_id"], r["seed"])][r["arm"]] = float(r["success"])

    def per_task(need: tuple[str, ...], f: Any) -> dict[str, list[float]]:
        out: dict[str, list[float]] = defaultdict(list)
        for (task, _seed), arms in sorted(cell.items()):
            if all(a in arms for a in need):
                out[task].append(f(arms))
        return dict(out)

    main = _decompose(per_task((x, y), lambda a: a[x] - a[y]))
    out: dict[str, float | int | None] = {
        "sd_between": round(main["sd_between"], PLACES), "sd_within": round(main["sd_within"], PLACES),
        "k": main["k"], "sd_between_int": None, "sd_within_int": None, "between_raw": round(main["between_raw"], PLACES),
        "between_raw_int": None}
    try:
        inter = _decompose(per_task(_INTERACTION_ARMS, lambda a: (a["D"] - a["C"]) - (a["B"] - a["A"])))
    except ValueError:
        return out
    out.update(sd_between_int=round(inter["sd_between"], PLACES), sd_within_int=round(inter["sd_within"], PLACES),
               between_raw_int=round(inter["between_raw"], PLACES))
    return out

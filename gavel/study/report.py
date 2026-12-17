"""The 2x2 report (M6 D15): factorial contrasts with task-cluster bootstrap CIs, paired wins and McNemar with Holm.

Rows are dicts: `task_id`, `arm` (A, B, C or D), `seed`, `success` (a bool, or a per-task rate) and the other metrics
of `RunMetrics`. The arms are native/full (A), native/category (B), nlt/full (C) and nlt/category (D): exposure is
B and D against A and C, format is C and D against A and B. Reporting only: the bootstrap's seeded `random.Random`
is never part of a run or its replay (F24)."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import Any

from gavel.bench.stats import holm, mcnemar_exact, paired_counts

ARMS = ("A", "B", "C", "D")
CONTRASTS: dict[str, Callable[[dict[str, float]], float]] = {
    "exposure": lambda c: ((c["B"] - c["A"]) + (c["D"] - c["C"])) / 2,  # the mean over formats of category - full
    "format": lambda c: ((c["C"] - c["A"]) + (c["D"] - c["B"])) / 2,  # the mean over exposures of nlt - native
    "interaction": lambda c: (c["D"] - c["C"]) - (c["B"] - c["A"]),
}
N_BOOT, SEED, PLACES = 10_000, 0, 6


def _task_cells(rows: Sequence[dict]) -> dict[str, dict[str, float]]:
    """task_id -> arm -> the mean success over that task's rows of the arm."""
    sums: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        sums[r["task_id"]][r["arm"]].append(float(r["success"]))
    return {t: {a: sum(v) / len(v) for a, v in arms.items()} for t, arms in sums.items()}


def _bootstrap(values: list[float]) -> tuple[float, float]:
    """The 95% percentile CI of the mean over tasks, resampling tasks (10,000 draws, seed 0)."""
    rng = random.Random(SEED)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(N_BOOT))
    return means[int(0.025 * (N_BOOT - 1))], means[int(0.975 * (N_BOOT - 1) + 0.5)]


def factorial_2x2(rows: Sequence[dict]) -> dict[str, dict[str, Any]]:
    """{exposure, format, interaction}: each {estimate, ci: [lo, hi], n_tasks}, over the tasks with all four arms."""
    cells = {t: c for t, c in sorted(_task_cells(rows).items()) if all(a in c for a in ARMS)}
    if not cells:
        raise ValueError("no task has a row in every arm A, B, C and D")
    out = {}
    for name, contrast in CONTRASTS.items():
        per_task = [contrast(c) for c in cells.values()]
        lo, hi = _bootstrap(per_task)
        out[name] = {"estimate": round(sum(per_task) / len(per_task), PLACES), "ci": [round(lo, PLACES), round(hi, PLACES)],
                     "n_tasks": len(per_task)}
    return out


def contrast_ci(rows: Sequence[dict], arm: str, base: str) -> dict[str, Any]:
    """{name: "<arm>-<base>", estimate, ci: [lo, hi], n_tasks}: the mean over tasks of the per-task mean difference
    `arm - base` of `success`, over the tasks with rows in both arms, with its task-cluster bootstrap CI (D9)."""
    diffs = [c[arm] - c[base] for _t, c in sorted(_task_cells(rows).items()) if arm in c and base in c]
    if not diffs:
        raise ValueError(f"no task has a row in both arm {arm} and arm {base}")
    lo, hi = _bootstrap(diffs)
    return {"name": f"{arm}-{base}", "estimate": round(sum(diffs) / len(diffs), PLACES),
            "ci": [round(lo, PLACES), round(hi, PLACES)], "n_tasks": len(diffs)}


def paired_wins(rows: Sequence[dict], arm: str, base: str) -> dict[str, int]:
    """Tasks where `arm`'s mean success is above (won), below (lost) or equal to (tied) `base`'s, over the tasks that
    have rows in both."""
    won = lost = tied = 0
    for cell in _task_cells(rows).values():
        if arm in cell and base in cell:
            diff = cell[arm] - cell[base]
            won, lost, tied = won + (diff > 1e-12), lost + (diff < -1e-12), tied + (abs(diff) <= 1e-12)
    return {"won": won, "lost": lost, "tied": tied}


def aggregate(rows: Sequence[dict], base: str = "A") -> dict[str, Any]:
    """Per arm: `n` and the mean of `success` and of every other numeric metric over the runs that have it (a None is
    skipped, never counted as zero); then McNemar against arm `base` for every other arm, paired by (task_id, seed), with
    Holm across them. Everything is derived from the rows, so a report re-aggregates from the logs byte for byte."""
    by_arm: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_arm[r["arm"]].append(r)
    arms: dict[str, dict[str, float]] = {}
    for arm in sorted(by_arm):
        stat: dict[str, float] = {"n": len(by_arm[arm])}
        for key in sorted({k for r in by_arm[arm] for k in r} - {"task_id", "arm", "seed"}):
            vals = [float(r[key]) for r in by_arm[arm] if isinstance(r.get(key), bool | int | float)]
            if vals:
                stat[key] = round(sum(vals) / len(vals), PLACES)
        walls = sorted(float(r["wall_s"]) for r in by_arm[arm] if isinstance(r.get("wall_s"), int | float)
                       and not isinstance(r.get("wall_s"), bool))
        for pct in (50, 95):
            if walls:
                stat[f"wall_s_p{pct}"] = round(walls[math.ceil(pct / 100 * len(walls)) - 1], PLACES)
        arms[arm] = stat
    out: dict[str, Any] = {"arms": arms, "mcnemar": {}}
    if base in by_arm:
        base_runs = {(r["task_id"], r.get("seed")): bool(r["success"]) for r in by_arm[base]}
        raw: dict[str, tuple[int, int]] = {}
        for arm in sorted(set(by_arm) - {base}):
            keys = sorted((k for k in base_runs if (k[0], k[1]) in {(r["task_id"], r.get("seed")) for r in by_arm[arm]}),
                          key=lambda k: (str(k[0]), str(k[1])))
            there = {(r["task_id"], r.get("seed")): bool(r["success"]) for r in by_arm[arm]}
            raw[arm] = paired_counts([base_runs[k] for k in keys], [there[k] for k in keys])
        p = {arm: mcnemar_exact(b, c) for arm, (b, c) in raw.items()}
        adjusted = holm(p)
        out["mcnemar"] = {arm: {"b": raw[arm][0], "c": raw[arm][1], "p": round(p[arm], PLACES),
                                "p_holm": round(adjusted[arm], PLACES)} for arm in sorted(raw)}
    return out

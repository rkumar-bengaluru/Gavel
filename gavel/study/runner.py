"""The study runner (M6 D15; F10, F16): every cell of a prereg, each run through `run_once` against WinSim.

Runs go arm by arm, task by task, repeat by repeat; repeat r has seed `seed_base + r`, passed as the profile's `seed`
override and as the WinSim seed. Each run gets its own runs dir, `<results>/<arm>/<task>/<seed>/`, and so its own
ledger.sqlite: a crashed run's open entries can never be inherited by the next run of the same task and seed (D19).
A final experiment takes `FINAL.lock` with an exclusive create before its first run. `results.json` is written as JCS
by `build_results`, from the logs alone, so `gavel bench report` re-aggregates it byte for byte."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.core.canon import canonical
from gavel.core.events import read_events
from gavel.models.factory import make_adapter
from gavel.models.profiles import load_profile
from gavel.study import golden
from gavel.study.approvals import BenchApprovalPort
from gavel.study.assemble import RunSpec, run_once
from gavel.study.golden import GoldenTask
from gavel.study.metrics import StudyError, completeness_sweep, metrics_for
from gavel.study.prereg import LOCK, Prereg, PreregRefused, resolve_tasks, results_dir
from gavel.study.report import ARMS, aggregate, factorial_2x2, paired_wins
from gavel.tools.servers import winsim_spec

PREREG_RECORD = "prereg.json"
RESULTS = "results.json"


def _take_lock(results: Path, p: Prereg) -> None:
    results.mkdir(parents=True, exist_ok=True)
    try:
        with open(results / LOCK, "x", encoding="utf-8") as f:  # exclusive create: a final runs once
            f.write(p.sha256 + "\n")
    except FileExistsError as exc:
        raise PreregRefused("already_run", f"{LOCK} exists; a final runs once (a re-run needs a new prereg id)") from exc


def _run_one(p: Prereg, arm: str, task: GoldenTask, seed: int, results: Path,
             adapter_factory: Callable[[Any], Any]) -> None:
    runs_dir = results / arm / task.id / str(seed)
    runs_dir.mkdir(parents=True, exist_ok=False)  # one runs dir, and so one ledger, per run (F16)
    servers = [winsim_spec(task.scenario, seed, catalogue="full")]
    overrides = {**p.arms[arm], "seed": seed}
    budgets = Budgets(**{**p.budgets, **({"steps": 1} if task.kind == "call" else {})})  # a call task: one step
    run_once(RunSpec(
        profile_name=p.profile, overrides=overrides, task_text=task.prompt, servers=servers, runs_dir=str(runs_dir),
        approval_port=BenchApprovalPort(servers, []), adapter_factory=adapter_factory, budgets=budgets,
        run_mode="bench", profile=load_profile(p.profile, overrides),
    ))


def run_prereg(p: Prereg, *, adapter_factory: Callable[[Any], Any] = make_adapter, runs_root: Path) -> Path:
    """Run every cell; return the results dir. PreregRefused before any run for a task the experiment may not read,
    no task at all, a provider other than ollama or an impl other than winsim (checked here too, so a caller that
    skips check_runnable still makes no billed call and touches no real machine), a final that already ran, or a
    non-final whose results dir is not empty."""
    tasks = resolve_tasks(p)
    if (provider := load_profile(p.profile).provider) != "ollama" or p.impl != "winsim":
        raise PreregRefused("not_ollama" if provider != "ollama" else "not_winsim",
                            f"bench runs use ollama on WinSim only, not {provider} on {p.impl}")
    if not tasks:
        raise PreregRefused("no_tasks", f"split {p.split} holds no golden task")
    results = results_dir(p, runs_root)
    if p.final:
        _take_lock(results, p)
    elif results.is_dir() and any(results.iterdir()):
        raise PreregRefused("results_exist", "this prereg's results dir is not empty (a re-run needs a new prereg id)")
    results.mkdir(parents=True, exist_ok=True)
    (results / PREREG_RECORD).write_bytes(canonical({"sha256": p.sha256, "doc": p.doc}))
    for arm in p.arms:
        for task in tasks:
            for r in range(p.k):
                _run_one(p, arm, task, p.seed_base + r, results, adapter_factory)
    (results / RESULTS).write_bytes(build_results(results))
    return results


def cell_runs(results: Path) -> list[tuple[str, str, int, Path]]:
    """(arm, task id, seed, run dir) of every run under the results dir, sorted. StudyError for a runs dir that does
    not hold exactly one run."""
    out = []
    for runs_dir in Path(results).glob("*/*/*"):
        if not runs_dir.is_dir():
            continue
        arm, task_id, seed = runs_dir.relative_to(results).parts
        runs = [d for d in runs_dir.iterdir() if (d / "events.jsonl").is_file()]
        if len(runs) != 1 or not seed.isdigit():
            raise StudyError(f"{arm}/{task_id}/{seed} holds {len(runs)} runs, not one")
        out.append((arm, task_id, int(seed), runs[0]))
    return sorted(out, key=lambda c: (c[0], c[1], c[2]))


def _tasks(ids: Iterable[str]) -> dict[str, GoldenTask]:
    root = golden.GOLDEN_DIR
    known = {t.id: t for t in golden.load_golden("dev", root=root)}
    if set(ids) - set(known):
        known = {t.id: t for t in golden.load_golden(None, root=root)}
    if missing := sorted(set(ids) - set(known)):
        raise StudyError(f"no golden task {', '.join(missing)}")
    return known


def build_results(results: Path) -> bytes:
    """results.json, from the logs and the prereg record alone: one row per run, the per-arm aggregate with McNemar
    against arm A, paired wins against A, and the 2x2 when arms A to D are all there. JCS bytes."""
    cells = cell_runs(results)
    tasks = _tasks({c[1] for c in cells})
    rows = []
    for arm, task_id, seed, run_dir in cells:
        events, _ = read_events(run_dir / "events.jsonl")
        finished = [e for e in events if e.kind == kinds.RUN_FINISHED]
        rows.append({"arm": arm, "task_id": task_id, "seed": seed, "run_id": run_dir.name,
                     "status": finished[-1].payload.get("status") if finished else None,
                     **dataclasses.asdict(metrics_for(run_dir, tasks[task_id]))})
    arms = {r["arm"] for r in rows}
    out: dict[str, Any] = {"prereg": json.loads((Path(results) / PREREG_RECORD).read_text(encoding="utf-8")),
                           "rows": rows, "aggregate": aggregate(rows)}
    if "A" in arms:
        out["paired_wins"] = {a: paired_wins(rows, a, "A") for a in sorted(arms - {"A"})}
    if set(ARMS) <= arms:
        out["factorial_2x2"] = factorial_2x2(rows)
    return canonical(out)


def completeness(results: Path, ks: Iterable[int]) -> dict[int, float]:
    """The completeness sweep (D7) over the results' runs, against the first run's manifest bundle (F25)."""
    cells = cell_runs(results)
    if not cells:
        raise StudyError("no run under the results dir")
    tasks = _tasks({c[1] for c in cells})
    first, _ = read_events(cells[0][3] / "events.jsonl")
    bundle = first[0].payload["fingerprint"]["config"]["port"]["manifest_bundle_hash"]
    return completeness_sweep([c[3] for c in cells], [tasks[c[1]] for c in cells], ks, bundle_hash=bundle)

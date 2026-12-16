"""The study runner (M6 D15; F10, F16): every cell of a prereg, each run through `run_once` against WinSim.

Runs go arm by arm, task by task, repeat by repeat; repeat r has seed `seed_base + r`, passed as the profile's `seed`
override and as the WinSim seed. Each run gets its own runs dir, `<results>/<arm>/<task>/<seed>/`, and so its own
ledger.sqlite: a crashed run's open entries can never be inherited by the next run of the same task and seed (D19).
A final experiment takes `FINAL.lock` with an exclusive create before its first run. `results.json` is written as JCS
by `build_results` from the results dir (the logs, plus the prereg and each golden task's doc recorded in prereg.json
at run time), so `gavel bench report` re-aggregates it byte for byte even after a golden file changes. The metrics also
read live repo files: the manifests, the scenarios and the WinSim catalogue fixtures. prereg.json records their hashes
(`inputs`), and `build_results` and `completeness` refuse (`live_files_changed`) when a live one differs (M6 I1).
A cell whose run failed in the harness holds `harness_error.json` and is never a row (M6b D5, gavel/study/cells.py);
a non-final experiment stopped part way continues under `resume`.
Runs are `run_once` with run_mode "live" (D15), so every gate and policy decider sees a live mutation. The wall budget
is the prereg's `budgets.wall_s`, unbounded when absent, the same for every arm (I2): it is recorded, so it replays."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from gavel.bench.winsim import catalogue
from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.core.canon import canonical
from gavel.core.events import read_events
from gavel.models.factory import make_adapter
from gavel.models.profiles import load_profile
from gavel.study import cells, golden
from gavel.study.approvals import BenchApprovalPort
from gavel.study.assemble import RunSpec, run_once
from gavel.study.golden import GoldenTask
from gavel.study.metrics import StudyError, completeness_sweep, metrics_for
from gavel.study.prereg import (
    LOCK,
    Prereg,
    PreregRefused,
    git_head,
    overlay_refusals,
    rerun_refusal,
    resolve_tasks,
    results_dir,
    seed_refusal,
    split_arm,
)
from gavel.study.report import ARMS, aggregate, contrast_ci, factorial_2x2, paired_wins
from gavel.tools import local_registry
from gavel.tools.servers import winsim_spec

PREREG_RECORD = "prereg.json"
RESULTS = "results.json"
MAX_CONSECUTIVE_ERRORS = 3  # D5: three harness errors in a row stop the experiment (harness_failing)


def _take_lock(results: Path, p: Prereg) -> None:
    results.mkdir(parents=True, exist_ok=True)
    try:
        with open(results / LOCK, "x", encoding="utf-8") as f:  # exclusive create: a final runs once
            f.write(p.sha256 + "\n")
    except FileExistsError as exc:
        raise PreregRefused("already_run", f"{LOCK} exists; a final runs once (a re-run needs a new prereg id)") from exc


def _run_one(p: Prereg, arm: str, task: GoldenTask, seed: int, cell: Path,
             adapter_factory: Callable[[Any], Any]) -> str:
    """Run one cell into its (empty) runs dir; return "finished" or "error" (D5). A run that raised any Exception
    other than PreregRefused, or whose log is sealed `errored`, leaves `harness_error.json` beside it. An
    `interrupted` run raises KeyboardInterrupt: the experiment stops, and the cell is partial for --resume."""
    cell.mkdir(parents=True, exist_ok=True)  # empty: one runs dir, and so one ledger, per run (F16)
    servers = [winsim_spec(task.scenario, seed, catalogue="full")]
    profile_overrides, overlay = split_arm(p.arms[arm])  # D6: the overlay is not a profile field
    overrides = {**profile_overrides, "seed": seed}
    budgets = Budgets(**{"wall_s": float("inf"), **p.budgets,  # no wall_s: unbounded, so time never censors an arm
                         **({"steps": 1} if task.kind == "call" else {})})  # a call task: one step
    try:
        result, run_dir = run_once(RunSpec(
            profile_name=p.profile, overrides=overrides, task_text=task.prompt, servers=servers, runs_dir=str(cell),
            approval_port=BenchApprovalPort(servers, []), adapter_factory=adapter_factory, budgets=budgets,
            run_mode="live", profile=load_profile(p.profile, overrides), overlay_profile=overlay,
        ))
    except PreregRefused:
        raise
    except Exception as exc:  # noqa: BLE001 - any harness failure is recorded, and the experiment goes on (D5)
        cells.write_error(cell, type(exc).__name__, str(exc))
        return "error"
    if result.status == "interrupted":
        raise KeyboardInterrupt(f"{arm}/{task.id}/{seed} was interrupted")
    if result.status == "errored":
        events, _ = read_events(run_dir / "events.jsonl")
        finished = [e for e in events if e.kind == kinds.RUN_FINISHED]
        type_, _, message = str(finished[-1].payload.get("error", "")).partition(": ")  # the loop's "<type>: <msg>"
        cells.write_error(cell, type_, message)
        return "error"
    return "finished"


def _preflight(p: Prereg, adapter_factory: Callable[[Any], Any]) -> None:
    """F10: the model is there before any run (and before a final's lock): the first arm's adapter's preflight."""
    arm = next(iter(p.arms))
    try:
        adapter = adapter_factory(load_profile(p.profile, {**split_arm(p.arms[arm])[0], "seed": p.seed_base}))
        if (check := getattr(adapter, "preflight", None)) is not None:  # adapters other than Ollama's: no call
            check()
    except Exception as exc:  # any failure to reach the model refuses the experiment, and no lock is taken
        raise PreregRefused("model_unavailable", f"{type(exc).__name__}: {exc}") from exc


def _resume_refusal(p: Prereg, results: Path, git_sha: str | None) -> str | None:
    """D5: the first pass's record must be this prereg's, at this commit, on these live files."""
    try:
        record = _record(results)
    except StudyError as exc:
        return f"resume_mismatch: {exc}"
    if record.get("sha256") != p.sha256:
        return f"resume_mismatch: {PREREG_RECORD} records another prereg (sha256 {record.get('sha256')})"
    if record.get("git_sha") != git_sha:
        return f"resume_code_changed: HEAD is {git_sha}, the first pass ran at {record.get('git_sha')}"
    try:
        check_live_files(results)
    except StudyError as exc:
        return str(exc)
    return None


def run_prereg(p: Prereg, *, adapter_factory: Callable[[Any], Any] = make_adapter, runs_root: Path,
               resume: bool = False, repo: Path | None = None) -> Path:
    """Run every cell; return the results dir. PreregRefused before any run for a task the experiment may not read,
    no task at all, a provider other than ollama or an impl other than winsim (checked here too, so a caller that
    skips check_runnable still makes no billed call and touches no real machine), an arm overlay no manifest declares
    (`unknown_overlay`, D6), seeds outside the split's range, a final that already ran, a results dir that is not
    empty (unless resuming), a resume refusal (D5), or a model the preflight cannot reach (`model_unavailable`).
    `repo` is the checkout whose HEAD prereg.json records as
    `git_sha` (null without one). Harness errors are recorded per cell; three in a row raise `harness_failing`,
    and an interrupted run raises KeyboardInterrupt. Under `resume`, finished cells are skipped and error or partial
    ones retired and re-run."""
    tasks = resolve_tasks(p)
    if (provider := load_profile(p.profile).provider) != "ollama" or p.impl != "winsim":
        raise PreregRefused("not_ollama" if provider != "ollama" else "not_winsim",
                            f"bench runs use ollama on WinSim only, not {provider} on {p.impl}")
    if not tasks:
        raise PreregRefused("no_tasks", f"split {p.split} holds no golden task")
    results = results_dir(p, runs_root)
    git_sha = git_head(repo) if repo is not None else None
    rerun = rerun_refusal(p, runs_root, resume=resume)  # resume_final for a final
    resuming = rerun is None and resume and results.is_dir() and any(results.iterdir())
    if unknown := overlay_refusals(p):  # D6: an arm must not silently run without its overlay
        raise PreregRefused("unknown_overlay", ", ".join(unknown))
    for refusal in (seed_refusal(p), rerun, _resume_refusal(p, results, git_sha) if resuming else None):
        if refusal is not None:
            raise PreregRefused(*refusal.split(": ", 1))
    _preflight(p, adapter_factory)
    if p.final:
        _take_lock(results, p)  # exclusive create: two racing runs cannot both pass
    results.mkdir(parents=True, exist_ok=True)
    if not resuming:  # resuming, prereg.json was checked above and is not rewritten
        (results / PREREG_RECORD).write_bytes(canonical({
            "sha256": p.sha256, "doc": p.doc, "tasks": _task_docs(tasks), "git_sha": git_sha,
            "inputs": live_inputs(t.scenario.name for t in tasks)}))
    in_a_row = 0
    for arm in p.arms:
        for task in tasks:
            for r in range(p.k):
                cell = results / arm / task.id / str(p.seed_base + r)
                state = cells.cell_state(cell)
                if state == "finished":
                    continue
                if state != "empty":
                    cells.retire(results, cell)
                if _run_one(p, arm, task, p.seed_base + r, cell, adapter_factory) == "finished":
                    in_a_row = 0
                    continue
                in_a_row += 1
                if in_a_row >= MAX_CONSECUTIVE_ERRORS:
                    error = json.loads((cell / cells.HARNESS_ERROR).read_text(encoding="utf-8"))
                    raise PreregRefused("harness_failing", f"{in_a_row} harness errors in a row, the last at "
                                                           f"{arm}/{task.id}/{p.seed_base + r} ({error['type']}: "
                                                           f"{error['message']})")
    (results / RESULTS).write_bytes(build_results(results))
    return results


def cell_runs(results: Path) -> list[tuple[str, str, int, Path]]:
    """(arm, task id, seed, run dir) of every row's run under the results dir, sorted; harness-error cells and `_`
    names are not rows (cells.skipped). StudyError for a runs dir that does not hold exactly one run."""
    out = []
    for runs_dir in Path(results).glob("*/*/*"):
        if not runs_dir.is_dir() or cells.skipped(results, runs_dir):
            continue
        arm, task_id, seed = runs_dir.relative_to(results).parts
        runs = cells.run_dirs(runs_dir)
        if len(runs) != 1 or not seed.isdigit():
            raise StudyError(f"{arm}/{task_id}/{seed} holds {len(runs)} runs, not one")
        out.append((arm, task_id, int(seed), runs[0]))
    return sorted(out, key=lambda c: (c[0], c[1], c[2]))


def live_bundle_hash(core: bool) -> str:
    """The live manifests' bundle hash, as a run's registry has it (with the core tools for a small profile)."""
    return local_registry(**({"core": True} if core else {})).bundle_hash()


def _digest(path: Path) -> str | None:
    try:
        return golden.digest(path)
    except OSError:
        return None  # a missing file: recorded or compared as null


def live_inputs(scenarios: Iterable[str]) -> dict[str, Any]:
    """The live repo files the metrics read, hashed (I1): the manifest bundle (with the core tools, so every manifest
    a metric reads), each named WinSim scenario, and the WinSim catalogue fixtures (`_defaults` reads them)."""
    return {"bundle_hash": live_bundle_hash(core=True),
            "scenarios": {n: _digest(golden.SCENARIOS_DIR / n) for n in sorted(set(scenarios))},
            "winsim": {f.name: _digest(f) for f in (catalogue.CATALOGUE_FILE, *catalogue.SERVICES_FILES)}}


def _record(results: Path) -> dict[str, Any]:
    try:
        record = json.loads((Path(results) / PREREG_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StudyError(f"{PREREG_RECORD} is missing or does not parse ({exc})") from exc
    if not isinstance(record, dict):
        raise StudyError(f"{PREREG_RECORD} is not a mapping")
    return record


def check_live_files(results: Path) -> None:
    """StudyError `live_files_changed` when a live file the metrics read is not what the run recorded (I1). A
    record without input hashes fails closed: the results cannot be re-read against known files."""
    recorded = _record(results).get("inputs")
    if not isinstance(recorded, dict) or not isinstance(recorded.get("scenarios"), dict):
        raise StudyError(f"live_files_changed: {PREREG_RECORD} records no input hashes, so the live files cannot be "
                         "checked")
    live = live_inputs(recorded["scenarios"])
    changed = [] if recorded.get("bundle_hash") == live["bundle_hash"] else ["the manifest bundle"]
    for group in ("scenarios", "winsim"):
        rec = recorded.get(group) if isinstance(recorded.get(group), dict) else {}
        changed += [f"{group} {n}" for n in sorted(set(rec) | set(live[group])) if rec.get(n) != live[group].get(n)]
    if changed:
        raise StudyError(f"live_files_changed: {', '.join(changed)} differ from the run's (re-run under a new prereg, "
                         "or restore the files)")


def _task_docs(tasks: Iterable[GoldenTask]) -> dict[str, dict[str, Any]]:
    """Each task's golden doc and file digest, recorded in prereg.json so re-aggregation reads no golden file."""
    out = {}
    for t in tasks:
        path = golden.GOLDEN_DIR / f"{t.id}.yaml"
        out[t.id] = {"doc": golden.read_doc(path), "sha256": golden.digest(path)}
    return out


def _tasks(results: Path) -> dict[str, GoldenTask]:
    """The golden tasks as recorded at run time (StudyError for a record that is missing or does not parse)."""
    record = _record(results)
    try:
        return {tid: golden.task_from_doc(r["doc"], f"{tid}.yaml") for tid, r in record["tasks"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise StudyError(f"{PREREG_RECORD} holds no usable task record ({exc})") from exc


def build_results(results: Path) -> bytes:
    """results.json, from the logs and the prereg record alone: one row per run, the per-arm aggregate with McNemar
    against the base arm (the right side of the prereg's primary contrast), paired wins against it, the contrast CI
    and the 2x2 when arms A to D are all there, and the harness-error cells per arm (D5). JCS bytes. StudyError
    `live_files_changed` first, when a live file the metrics read differs from the run's (I1)."""
    check_live_files(results)
    found = cell_runs(results)
    tasks = _tasks(results)
    if missing := sorted({c[1] for c in found} - set(tasks)):
        raise StudyError(f"{PREREG_RECORD} records no task {', '.join(missing)}")
    rows = []
    for arm, task_id, seed, run_dir in found:
        events, _ = read_events(run_dir / "events.jsonl")
        finished = [e for e in events if e.kind == kinds.RUN_FINISHED]
        rows.append({"arm": arm, "task_id": task_id, "seed": seed, "run_id": run_dir.name,
                     "status": finished[-1].payload.get("status") if finished else None,
                     **dataclasses.asdict(metrics_for(run_dir, tasks[task_id]))})
    arms = {r["arm"] for r in rows}
    record = _record(results)
    try:
        arm, base = str(record["doc"]["primary_contrast"]).split("-")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise StudyError(f"{PREREG_RECORD} records no usable primary_contrast ({exc})") from exc
    if base not in arms:
        raise StudyError(f"no_base_rows: the base arm {base} of {arm}-{base} has no run under the results dir")
    try:
        primary = contrast_ci(rows, arm, base)
    except ValueError as exc:
        raise StudyError(str(exc)) from exc
    out: dict[str, Any] = {"prereg": record, "rows": rows, "aggregate": aggregate(rows, base), "base_arm": base,
                           "harness_errors": cells.harness_errors(results),
                           "paired_wins": {a: paired_wins(rows, a, base) for a in sorted(arms - {base})},
                           "primary_contrast": primary}
    if set(ARMS) <= arms:
        out["factorial_2x2"] = factorial_2x2(rows)
    return canonical(out)


def completeness(results: Path, ks: Iterable[int]) -> dict[int, float]:
    """The completeness sweep (D7) over the results' runs, against the first run's manifest bundle (F25), which must
    be the live manifests' bundle, since `_catalogue` reads those (I1); every live input is checked first."""
    check_live_files(results)
    found = cell_runs(results)
    if not found:
        raise StudyError("no run under the results dir")
    tasks = _tasks(results)
    first, _ = read_events(found[0][3] / "events.jsonl")
    port = first[0].payload["fingerprint"]["config"]["port"]
    bundle = port["manifest_bundle_hash"]
    if bundle != live_bundle_hash(core="core_tools" in port):
        raise StudyError(f"live_files_changed: the runs' manifest bundle {bundle} is not the live manifests'")
    return completeness_sweep([c[3] for c in found], [tasks[c[1]] for c in found], ks, bundle_hash=bundle)

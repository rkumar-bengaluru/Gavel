"""`gavel bench mde | pilot | seal | run | report | completeness` (M6 D15). Exit 0 ok, 2 refused (a run failure included);
`report` exits 1 when the stored results.json is not what the logs re-aggregate to, a verification result (R38);
`report` and `completeness` exit 2 `live_files_changed` when a live file the metrics read is not the run's (M6 I1).
`run --resume` continues a non-final experiment (M6b D5); `run` exits 130 when a run was interrupted.
Every printed line passes through escape_text."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import gavel
from gavel.cli.escape import escape_text
from gavel.models.factory import make_adapter
from gavel.study import golden
from gavel.study.cells import harness_errors, partial_cells
from gavel.study.golden import GoldenError
from gavel.study.metrics import StudyError
from gavel.study.power import estimate_pilot, prereg_mdes
from gavel.study.prereg import (
    LOCK,
    NO_MDE_EXPERIMENTS,
    Prereg,
    PreregError,
    PreregRefused,
    check_runnable,
    load_prereg,
    mde_refusals,
    resolve_tasks,
    results_dir,
)
from gavel.study.report import ARMS
from gavel.study.runner import RESULTS, build_results, completeness, run_prereg

REPO = Path(gavel.__file__).resolve().parents[1]  # the checkout whose tracked code must be committed
TEST_PROFILE_PREFIX = "test-"


def _say(*lines: object) -> None:
    for line in lines:
        print(escape_text(line))


def cmd_mde(prereg: str) -> int:
    """F11: the primary and interaction MDEs at the prereg's k, and whether the stated ones match."""
    try:
        p = load_prereg(Path(prereg))
        if p.experiment in NO_MDE_EXPERIMENTS:
            raise PreregRefused("no_mde_experiment", f"a {p.experiment} experiment states no MDE")
        n = len(resolve_tasks(p))
        mde, interaction = prereg_mdes(n, p.pilot, p.k, p.alpha, p.power)
    except (PreregError, PreregRefused, ValueError) as exc:
        _say(f"refused: {exc}")
        return 2
    _say(f"primary {p.primary_contrast}: mde {mde!r} at k={p.k} over n_tasks={n} (pilot k={p.pilot.k})",
         f"interaction (D-C)-(B-A): mde_interaction {interaction!r} at k={p.k} over n_tasks={n}")
    if p.mde is None or p.mde_interaction is None:
        _say("no mde stated yet: copy these into the prereg")
        return 0
    if refusals := mde_refusals(p, n):
        _say(*refusals)
        return 2
    _say("stated mde matches")
    return 0


def cmd_pilot(results: str) -> int:
    """D2: the pilot block for the next prereg, estimated from a finished results dir's rows as the logs re-aggregate
    them (live files checked), refused when the stored results.json is missing or differs."""
    where = Path(results)
    try:
        data = build_results(where)
        stored = (where / RESULTS).read_bytes() if (where / RESULTS).is_file() else None
        if stored != data:
            raise StudyError(f"no {RESULTS} under {results} (run the pilot first)" if stored is None else
                             f"{RESULTS} differs from what the logs re-aggregate to")
        doc = json.loads(data)
        est = estimate_pilot(doc["rows"], doc["prereg"]["doc"]["primary_contrast"])
    except Exception as exc:  # noqa: BLE001 - any failure: one escaped line, never a raw traceback
        _say(f"refused: {type(exc).__name__}: {exc}")
        return 2
    _say("pilot:", *(f"  {key}: {'null' if est[key] is None else repr(est[key])}"
                     for key in ("sd_between", "sd_within", "k", "sd_between_int", "sd_within_int")),
         f"# between_raw {est['between_raw']!r}", f"# between_raw_int {est['between_raw_int']!r}")
    if est["sd_between_int"] is None:  # T1a: say why the interaction pair is null
        missing = [a for a in ARMS if a not in {r["arm"] for r in doc["rows"]}]
        _say(f"# interaction null: arm {', '.join(missing)} missing" if missing else
             "# interaction null: too few tasks (or paired seeds) run in all of arms A to D")
    return 0


def cmd_seal(root: str | None) -> int:
    """Write SEALED.json for the golden root (default: the shipped set)."""
    where = Path(root) if root is not None else golden.GOLDEN_DIR
    try:
        sealed = golden.seal(where)
    except GoldenError as exc:
        _say(f"refused: {exc}")
        return 2
    (where / golden.SEALED).write_text(json.dumps(sealed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _say(f"sealed {len(sealed)} heldout file(s) in {golden.SEALED}")
    return 0


def _test_profile_refusals(p: Prereg) -> list[str]:
    """A `test-` profile is for tests only: `gavel bench run` never runs one (`test_profile:<arm>:<name>`). Checked
    here, not in check_runnable, so library-level tests keep building runnable preregs on test-frontier."""
    return [f"test_profile:{arm}:{p.profile}" for arm in p.arms] if p.profile.startswith(TEST_PROFILE_PREFIX) else []


def cmd_run(prereg: str, runs_dir: str, cache: bool, repo: str | None, resume: bool = False) -> int:
    """Exit 130 when a run was interrupted (Ctrl+C): a non-final continues with --resume, a final never does (D5)."""
    try:
        p = load_prereg(Path(prereg))
    except PreregError as exc:
        _say(f"refused: {exc}")
        return 2
    checkout = Path(repo) if repo is not None else REPO
    refusals = check_runnable(p, repo=checkout, cache=cache, runs_root=Path(runs_dir), resume=resume)
    if refusals := [*refusals, *_test_profile_refusals(p)]:
        _say("refused:", *(f"  {r}" for r in refusals))
        return 2
    locked = results_dir(p, Path(runs_dir)) / LOCK
    try:
        results = run_prereg(p, adapter_factory=make_adapter, runs_root=Path(runs_dir), resume=resume, repo=checkout)
    except KeyboardInterrupt:
        _say(f"interrupted: {results_dir(p, Path(runs_dir))}")
        if not p.final:
            _say("continue it with gavel bench run --resume")
        elif locked.is_file():
            _say(f"{LOCK} is kept: a final never resumes")
        return 130
    except PreregRefused as exc:
        _say(f"refused: {exc}")
        if p.final and locked.is_file():
            _say(f"{LOCK} is kept: this final does not run again (a re-run needs a new prereg id)")
        return 2
    except Exception as exc:  # noqa: BLE001 - any run failure: one escaped line, never a raw traceback
        _say(f"refused: the run failed ({type(exc).__name__}: {exc})")
        if p.final and locked.is_file():
            _say(f"{LOCK} is kept: this final does not run again (a re-run needs a new prereg id)")
        return 2
    _say(f"results: {results / RESULTS}")
    return 0


def _cell_lines(harness: dict, partial: dict) -> None:
    """D5, I1: harness-error and partial cells per arm; never rows, so never in n."""
    for arm, cells in harness.items():
        _say(f"arm {arm}: {len(cells)} harness error(s): {', '.join(f'{t}/{s}' for t, s in cells)}")
    for arm, cells in partial.items():
        _say(f"arm {arm}: {len(cells)} partial cell(s): {', '.join(f'{t}/{s}' for t, s in cells)}")


def _refused_report(where: Path, text: str) -> int:
    """A refused report still shows what a stopped final's gate needs: its harness errors and partial cells (I1)."""
    _say(f"refused: {text}")
    try:
        _cell_lines(harness_errors(where), partial_cells(where))
    except Exception as cells_exc:  # noqa: BLE001 - an unreadable results dir: the refusal above stands
        _say(f"cells unreadable: {type(cells_exc).__name__}: {cells_exc}")
    return 2


def cmd_report(results: str) -> int:
    where = Path(results)
    try:
        data = build_results(where)
    except (StudyError, GoldenError, OSError, ValueError) as exc:
        return _refused_report(where, str(exc))
    except Exception as exc:  # noqa: BLE001 - a malformed log: one escaped line, never a raw traceback (M3)
        return _refused_report(where, f"{type(exc).__name__}: {exc}")
    doc = json.loads(data)
    for arm, stat in doc["aggregate"]["arms"].items():
        _say(f"arm {arm}: n={stat['n']} success={stat.get('success')}")
    _cell_lines(doc.get("harness_errors", {}), doc.get("partial_cells", {}))
    if (c := doc.get("primary_contrast")) is not None:
        _say(f"primary {c['name']}: {c['estimate']} [{c['ci'][0]}, {c['ci'][1]}] over {c['n_tasks']} tasks")
    for name, c in doc.get("factorial_2x2", {}).items():
        _say(f"{name}: {c['estimate']} [{c['ci'][0]}, {c['ci'][1]}] over {c['n_tasks']} tasks")
    stored = where / RESULTS
    if stored.is_file() and stored.read_bytes() == data:
        _say(f"{RESULTS} re-aggregates byte for byte")
        return 0
    _say(f"{RESULTS} differs from what the logs re-aggregate to" if stored.is_file() else f"no {RESULTS}")
    return 1


def cmd_completeness(results: str, ks: list[int]) -> int:
    try:
        sweep = completeness(Path(results), ks)
    except (StudyError, GoldenError, OSError, ValueError) as exc:
        _say(f"refused: {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001 - a malformed log: one escaped line, never a raw traceback (M3)
        _say(f"refused: {type(exc).__name__}: {exc}")
        return 2
    _say(*(f"k={k} completeness {v!r}" for k, v in sweep.items()))
    return 0


def dispatch(args: argparse.Namespace) -> int:
    if args.bench_command == "mde":
        return cmd_mde(args.prereg)
    if args.bench_command == "pilot":
        return cmd_pilot(args.results)
    if args.bench_command == "seal":
        return cmd_seal(args.root)
    if args.bench_command == "run":
        return cmd_run(args.prereg, args.runs_dir, args.cache, args.repo, args.resume)
    if args.bench_command == "report":
        return cmd_report(args.results)
    return cmd_completeness(args.results, args.k)

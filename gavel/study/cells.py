"""A study cell's bookkeeping (M6b D5): `<results>/<arm>/<task>/<seed>/`, the runs dir of one run.

A cell is `finished` when it holds exactly one run sealed with an outcome status, `error` when it holds
`harness_error.json`, `partial` when it holds anything else (an interrupted or unsealed run) and `empty` when it holds
nothing. `bench run --resume` skips a finished cell and retires an error or partial one under `_retired/` before
running it again. Every top-level name starting with `_` is bookkeeping, never an arm (F17)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from gavel.core import kinds
from gavel.core.canon import canonical
from gavel.core.events import read_events
from gavel.study.metrics import StudyError

HARNESS_ERROR = "harness_error.json"
RETIRED = "_retired"
FINISHED = frozenset({"completed", "budget_exhausted", "halted", "refused"})
MESSAGE_CAP = 2000


def run_dirs(cell: Path) -> list[Path]:
    """The cell's runs: dirs holding an events.jsonl, less a replay's output dir beside the run."""
    return [d for d in Path(cell).iterdir()
            if (d / "events.jsonl").is_file() and ".replay-" not in d.name and ".cutpoint-" not in d.name]


def run_status(run_dir: Path) -> str | None:
    """The run's last `run.finished` status; None for an unsealed run."""
    events, _ = read_events(Path(run_dir) / "events.jsonl")
    finished = [e for e in events if e.kind == kinds.RUN_FINISHED]
    return finished[-1].payload.get("status") if finished else None


def cell_state(cell: Path) -> Literal["finished", "error", "partial", "empty"]:
    cell = Path(cell)
    if not cell.is_dir() or not any(cell.iterdir()):
        return "empty"
    if (cell / HARNESS_ERROR).exists():
        return "error"
    runs = run_dirs(cell)
    return "finished" if len(runs) == 1 and run_status(runs[0]) in FINISHED else "partial"


def write_error(cell: Path, type_: str, message: str) -> None:
    """`harness_error.json` (JCS): the failure's type and message, the message cut to 2,000 characters."""
    (Path(cell) / HARNESS_ERROR).write_bytes(canonical({"type": type_, "message": message[:MESSAGE_CAP]}))


def retire(results: Path, cell: Path) -> Path:
    """Move the cell dir to `<results>/_retired/<arm>/<task>/<seed>-<n>/`, n the first free number from 1."""
    arm, task, seed = Path(cell).relative_to(results).parts
    parent = Path(results) / RETIRED / arm / task
    parent.mkdir(parents=True, exist_ok=True)
    n = 1
    while (parent / f"{seed}-{n}").exists():
        n += 1
    return Path(cell).rename(parent / f"{seed}-{n}")


def skipped(results: Path, cell: Path) -> bool:
    """Not a row: a cell under a `_` name (bookkeeping such as `_retired`) or one that holds a harness error."""
    return Path(cell).relative_to(results).parts[0].startswith("_") or (Path(cell) / HARNESS_ERROR).exists()


def walk(results: Path) -> Iterator[tuple[str, str, int, Path]]:
    """(arm, task id, seed, cell) of every cell dir under an arm (not a `_` name), sorted. StudyError for a seed dir
    not a number."""
    found = []
    for cell in Path(results).glob("*/*/*"):
        arm, task, seed = cell.relative_to(results).parts
        if not cell.is_dir() or arm.startswith("_"):
            continue
        if not seed.isdigit():
            raise StudyError(f"{arm}/{task}/{seed} is not a seed dir")
        found.append((arm, task, int(seed), cell))
    yield from sorted(found, key=lambda c: c[:3])


def partial_cells(results: Path) -> dict[str, list[list[Any]]]:
    """{arm: [[task id, seed], ...]} of every cell that is neither finished nor a harness error: an interrupted or
    unsealed run, a runs dir with no log, or an empty cell (I1). Never rows. Sorted."""
    out: dict[str, list[list[Any]]] = {}
    for arm, task, seed, cell in walk(results):
        if cell_state(cell) in ("partial", "empty"):
            out.setdefault(arm, []).append([task, seed])
    return {arm: sorted(cells) for arm, cells in sorted(out.items())}


def harness_errors(results: Path) -> dict[str, list[list[Any]]]:
    """{arm: [[task id, seed], ...]} of every harness-error cell, sorted. StudyError for a seed dir not a number."""
    out: dict[str, list[list[Any]]] = {}
    for marker in Path(results).glob(f"*/*/*/{HARNESS_ERROR}"):
        arm, task, seed = marker.parent.relative_to(results).parts
        if arm.startswith("_"):
            continue
        if not seed.isdigit():
            raise StudyError(f"{arm}/{task}/{seed} is not a seed dir")
        out.setdefault(arm, []).append([task, int(seed)])
    return {arm: sorted(cells) for arm, cells in sorted(out.items())}

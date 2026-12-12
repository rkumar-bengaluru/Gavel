"""`gavel replay --cut-point policy --policies DIR RUN...` (design 11.2)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from gavel.cli.escape import escape_text
from gavel.core.ulid import new_ulid

if TYPE_CHECKING:
    from gavel.replay.cut_point import CutPointReport


def _step_number(step_id: str | None) -> str:
    return step_id.removeprefix("step-") if isinstance(step_id, str) else "?"


def _line(report: CutPointReport) -> str:
    div, run_id = report.divergence, report.run_id
    if div is None:
        text = f"run {escape_text(run_id)}: no divergence ({report.calls} calls)"
    elif div.kind == "trajectory":
        text = (f"run {escape_text(run_id)}: trajectory diverged at seq {div.seq}: "
                f"recorded {escape_text(div.recorded)}, new {escape_text(div.new)}")
    else:
        text = (f"run {escape_text(run_id)}: step {escape_text(_step_number(div.step_id))} "
                f"`{escape_text(div.tool)} {escape_text(div.args)}`: "
                f"recorded {escape_text(div.recorded)}, new {escape_text(div.new)}")
    if report.served_timeouts > 0:
        text += f"; {report.served_timeouts} recorded gate timeouts not re-evaluated"
    return text


def _skip_reason(src: Path) -> str | None:
    """A `runs/*` glob also matches replay output dirs and stray files; those are skipped, not refused."""
    if not src.is_dir():
        return "not a run folder"
    if ".replay-" in src.name or ".cutpoint-" in src.name:
        return "derived replay output"
    return None


def cmd_replay_cut_point(run_dirs: Sequence[str], policies: str) -> int:
    from gavel.policies import PolicyError
    from gavel.replay.cut_point import replay_cut_point
    from gavel.replay.source import ReplayRefused
    from gavel.tools.policy import load_policy_bundle

    try:
        bundle = load_policy_bundle(Path(policies))
    except PolicyError as exc:
        print(f"refused: policy: {escape_text(exc)}")
        return 2
    refused = diverged = False
    for run_dir in run_dirs:
        src = Path(run_dir).resolve()
        skip = _skip_reason(src)
        if skip:
            print(f"run {escape_text(src.name)}: skipped: {skip}")
            continue
        replay_id = new_ulid()
        out_dir = src.parent / f"{src.name}.cutpoint-{replay_id}"
        try:
            report = replay_cut_point(src, out_dir, bundle, run_id=replay_id)
        except ReplayRefused as exc:
            print(f"run {escape_text(src.name)}: refused: {escape_text(exc)}")
            refused = True
            continue
        except Exception as exc:  # noqa: BLE001  fail closed per run: no traceback, exit 2 (not 1) for a crash
            print(f"run {escape_text(src.name)}: refused: {escape_text(f'{type(exc).__name__}: {exc}')}")
            refused = True
            continue
        if report.warning:
            print(f"run {escape_text(report.run_id)}: warning: {escape_text(report.warning)}")
        print(_line(report))
        diverged = diverged or report.divergence is not None
    return 2 if refused else 1 if diverged else 0

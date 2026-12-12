"""`gavel replay --cut-point policy --policies DIR RUN...` (design 11.2)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from gavel.cli.escape import escape_text
from gavel.core.ulid import new_ulid


def _step_number(step_id: str | None) -> str:
    return step_id.removeprefix("step-") if isinstance(step_id, str) else "?"


def _line(run_id: str, report) -> str:
    div = report.divergence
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
        replay_id = new_ulid()
        out_dir = src.parent / f"{src.name}.cutpoint-{replay_id}"
        try:
            report = replay_cut_point(src, out_dir, bundle, run_id=replay_id)
        except ReplayRefused as exc:
            print(f"run {escape_text(src.name)}: refused: {escape_text(exc)}")
            refused = True
            continue
        if report.warning:
            print(f"run {escape_text(report.run_id)}: warning: {escape_text(report.warning)}")
        print(_line(report.run_id, report))
        diverged = diverged or report.divergence is not None
    return 2 if refused else 1 if diverged else 0

"""Exact replay: re-run the loop on recorded model/tool outputs and compare event streams."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.events import Event
from gavel.intercept.contract import Interceptor, ReplayDivergence
from gavel.replay.source import (
    ReplayApprovalPort,
    ReplayRefused,
    comparable,
    first_event,
    prepare,
    run_replay,
)
from gavel.tools import local_registry

__all__ = [
    "FidelityReport",
    "ReplayApprovalPort",
    "ReplayDivergence",
    "ReplayRefused",
    "compare_events",
    "replay_exact",
]


@dataclass(frozen=True)
class FidelityReport:
    equal: bool
    first_diff: dict | None
    events: int
    warning: str | None = None  # set when the source log was truncated and only its valid prefix replayed
    notes: tuple[str, ...] = ()  # environment differences between the recording and this replay
    served_timeouts: int = 0  # recorded gate timeouts served as replay boundaries, not re-evaluated (plan C9)


def compare_events(recorded: Sequence[Event], replayed: Sequence[Event]) -> FidelityReport:
    for a, b in zip(recorded, replayed, strict=False):
        da, db = comparable(a), comparable(b)
        for field in da:
            if da[field] != db[field]:
                diff = {"seq": a.seq, "field": field, "recorded": da[field], "replayed": db[field]}
                return FidelityReport(False, diff, len(recorded))
    if len(recorded) != len(replayed):
        diff = {"seq": min(len(recorded), len(replayed)), "field": "event_count",
                "recorded": len(recorded), "replayed": len(replayed)}
        return FidelityReport(False, diff, len(recorded))
    return FidelityReport(True, None, len(recorded))


def _environment_notes(recorded: Any, now: dict[str, Any]) -> tuple[str, ...]:
    if not isinstance(recorded, dict):
        return ()
    return tuple(
        f"environment differs: {k} {recorded[k]} -> {now.get(k)}" for k in recorded if recorded[k] != now.get(k)
    )


def replay_exact(
    run_dir: Path,
    out_dir: Path,
    *,
    extra_interceptors: Sequence[Interceptor] = (),
    run_id: str | None = None,
) -> FidelityReport:
    """Replay through the default `gavel run` pipeline; extra_interceptors adds any the run was recorded with.

    run_id names the replay log (the CLI passes the ULID it used for the replay folder). Raises ReplayRefused
    for a broken or malformed source run, and ReplayDivergence when replay cannot follow the recording.
    """
    src = prepare(Path(run_dir))
    registry = local_registry(src.servers, artifacts=src.artifacts, **({"core": True} if src.core_tools else {}),
                              **({"profile_name": src.overlay_profile} if src.overlay_profile else {}),
                              **({"qualify": src.qualify} if src.qualify else {}))  # F3c: only when recorded
    if not src.toy_on:
        registry.set_definitions("toy", [], impl="local")
    replayed = run_replay(src, out_dir, registry, run_id=run_id, extra_interceptors=extra_interceptors,
                          executor_factory=ReplayChangeExecutor)
    if replayed.divergence is not None:
        raise replayed.divergence
    now = first_event(replayed.events, kinds.RUN_STARTED).payload["fingerprint"]["environment"]
    notes = _environment_notes(src.fingerprint.get("environment"), now)
    return dataclasses.replace(compare_events(src.recorded, replayed.events), warning=src.warning, notes=notes,
                               served_timeouts=replayed.served_timeouts)

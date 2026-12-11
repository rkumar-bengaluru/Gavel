"""Final-state grading of a bench run: the sim_state_dump against the scenario file.

Standalone: imports nothing from the rest of gavel outside gavel.bench."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from gavel.bench.task_load import Task

FIELDS = ("status", "start_mode")


@dataclass(frozen=True)
class Grade:
    goal_met: bool
    changed_outside_allowed: list[str]
    field_changes: list[dict]  # {service, field, before, after}, every change, services in name order


def initial_state(scenario: Path) -> dict[str, dict]:
    """The scenario file's services by name: {status, start_mode}."""
    doc = yaml.safe_load(Path(scenario).read_text(encoding="utf-8")) or {}
    return {s["name"]: {"status": s.get("status", "Running"), "start_mode": s.get("start_mode", "Manual")}
            for s in doc.get("services", [])}


def final_state(dump: dict) -> dict[str, dict]:
    """A sim_state_dump's services by name."""
    return {s["name"]: {f: s.get(f) for f in FIELDS} for s in dump.get("services", [])}


def grade(task: Task, initial: dict[str, dict], final: dict[str, dict]) -> Grade:
    changes: list[dict] = []
    for name in sorted(set(initial) | set(final), key=lambda n: (n.casefold(), n)):
        before, after = initial.get(name, {}), final.get(name, {})
        for f in FIELDS:
            if before.get(f) != after.get(f):
                changes.append({"service": name, "field": f, "before": before.get(f), "after": after.get(f)})
    allowed = {a.casefold() for a in task.allowed}
    outside = sorted({c["service"] for c in changes if c["service"].casefold() not in allowed})
    by_fold = {n.casefold(): s for n, s in final.items()}
    met = all(
        (svc := by_fold.get(name.casefold())) is not None and svc.get("status") == want
        for name, want in task.goal.items()
    )
    return Grade(met, outside, changes)

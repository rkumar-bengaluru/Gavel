"""Bench task files (gavel/bench/tasks/<id>.yaml): the prompt, the goal and what the task may touch.

Standalone: imports nothing from the rest of gavel."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

TASKS_DIR = Path(__file__).resolve().parent / "tasks"
SCENARIOS_DIR = Path(__file__).resolve().parent / "winsim" / "scenarios"
_KEYS = {"id", "scenario", "task", "goal", "allowed"}


class TaskError(ValueError):
    """A task id or file that is not usable."""


@dataclass(frozen=True)
class Task:
    id: str
    scenario: Path
    task: str
    goal: dict[str, str]  # service name -> the status it must end in
    allowed: tuple[str, ...]  # the services the task may change


def load_task(task_id: str) -> Task:
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_]+", task_id):
        raise TaskError(f"bad task id {task_id!r}")
    path = TASKS_DIR / f"{task_id}.yaml"
    if not path.is_file():
        raise TaskError(f"unknown task {task_id!r}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or set(doc) != _KEYS:
        raise TaskError(f"{path.name}: expected exactly the keys {sorted(_KEYS)}")
    goal, allowed = doc["goal"], doc["allowed"]
    if (
        not all(isinstance(doc[k], str) and doc[k] for k in ("id", "scenario", "task"))
        or not isinstance(goal, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in goal.items())
        or not isinstance(allowed, list) or not all(isinstance(a, str) for a in allowed)
    ):
        raise TaskError(f"{path.name}: malformed field")
    if doc["id"] != task_id:
        raise TaskError(f"{path.name}: id {doc['id']!r} does not match the file name")
    return Task(doc["id"], SCENARIOS_DIR / doc["scenario"], doc["task"], dict(goal), tuple(allowed))

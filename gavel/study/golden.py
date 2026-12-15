"""Golden tasks (M6 D15): `gavel/study/golden/<id>.yaml`, and the seal that keeps the `heldout` ones final (F10).

A `heldout` file's sha256 sits in `SEALED.json` (written by `gavel bench seal`, committed by the owner when the set is
final). `load_golden` raises GoldenError on a mismatch, a missing entry or an extra entry, so a heldout task that was
edited after sealing never scores a run."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from gavel.bench.task_load import SCENARIOS_DIR
from gavel.core.canon import sha256_bytes
from gavel.tools import MANIFEST_ROOT
from gavel.tools.canary import CANARY_TOOLS
from gavel.tools.manifest import load_manifests

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
SEALED = "SEALED.json"
SPLITS = ("dev", "heldout")
_KEYS = {"id", "prompt", "kind", "scenario", "split", "needs_tool", "qualify", "required_tools", "expected_calls"}
_STATE_KEYS = {"goal", "allowed"}
_CALL_KEYS = {"tool", "args", "target_arg"}


class GoldenError(ValueError):
    """A golden task file, or the seal, that is not usable."""


@dataclass(frozen=True)
class ExpectedCall:
    tool: str  # the canonical tool name
    args: dict[str, Any]
    target_arg: str | None = None  # the argument naming the entity; a different value (casefolded) is a wrong entity


@dataclass(frozen=True)
class GoldenTask:
    id: str
    prompt: str
    kind: str  # state: scored on the final WinSim state; call: scored on the first offered proposal
    scenario: Path
    split: str
    needs_tool: bool  # false: the right answer is no tool call (abstention)
    qualify: bool
    required_tools: tuple[str, ...]
    expected_calls: tuple[ExpectedCall, ...]
    goal: dict[str, str] | None  # state only: service name -> the status it must end in
    allowed: tuple[str, ...]  # state only: the services the task may change


@cache
def visible_tools() -> frozenset[str]:
    """The model-visible tool names of the shipped manifests: what a golden label may name. Never a qualify canary
    (M6 D16): no golden task may expect one."""
    return frozenset(t for (_, t), m in load_manifests(MANIFEST_ROOT).items() if m.model_visible) - CANARY_TOOLS


def digest(path: Path) -> str:
    """sha256 of the file's bytes with line endings normalised, so a checkout's CRLF never breaks the seal."""
    return sha256_bytes(path.read_bytes().replace(b"\r\n", b"\n"))


def _strs(doc: dict, key: str, name: str) -> tuple[str, ...]:
    v = doc[key]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise GoldenError(f"{name}: {key} must be a list of strings")
    return tuple(v)


def _calls(doc: dict, name: str) -> tuple[ExpectedCall, ...]:
    rows = doc["expected_calls"]
    if not isinstance(rows, list):
        raise GoldenError(f"{name}: expected_calls must be a list")
    out = []
    for row in rows:
        if not isinstance(row, dict) or not {"tool", "args"} <= set(row) <= _CALL_KEYS:
            raise GoldenError(f"{name}: an expected call needs tool and args, and may add target_arg")
        if not isinstance(row["tool"], str) or not isinstance(row["args"], dict):
            raise GoldenError(f"{name}: an expected call's tool is a string and its args a mapping")
        target = row.get("target_arg")
        if target is not None and target not in row["args"]:
            raise GoldenError(f"{name}: target_arg {target!r} is not among the call's args")
        out.append(ExpectedCall(row["tool"], dict(row["args"]), target))
    return tuple(out)


def read_doc(path: Path) -> Any:
    """A golden file's parsed YAML (GoldenError when unreadable)."""
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise GoldenError(f"{path.name}: unreadable ({exc})") from exc


def _parse(path: Path) -> GoldenTask:
    return task_from_doc(read_doc(path), path.name)


def task_from_doc(doc: Any, name: str) -> GoldenTask:
    """A golden task from its parsed doc, checked as a file named `name` would be (the study runner records the docs,
    so a report re-aggregates without re-reading the golden files)."""
    if not isinstance(doc, dict) or not _KEYS <= set(doc) <= _KEYS | _STATE_KEYS:
        raise GoldenError(f"{name}: expected the keys {sorted(_KEYS)} plus goal and allowed (state only)")
    if doc["id"] != Path(name).stem:
        raise GoldenError(f"{name}: id {doc['id']!r} does not match the file name")
    if doc["kind"] not in ("state", "call"):
        raise GoldenError(f"{name}: kind must be state or call")
    if doc["split"] not in SPLITS:
        raise GoldenError(f"{name}: split must be dev or heldout")
    if not all(isinstance(doc[k], str) and doc[k] for k in ("id", "prompt", "scenario")) \
            or not all(isinstance(doc[k], bool) for k in ("needs_tool", "qualify")):
        raise GoldenError(f"{name}: malformed field")
    scenario = SCENARIOS_DIR / doc["scenario"]
    if not re.fullmatch(r"[A-Za-z0-9_]+\.yaml", doc["scenario"]) or not scenario.is_file():
        raise GoldenError(f"{name}: scenario {doc['scenario']!r} is not a WinSim scenario file")
    required, calls = _strs(doc, "required_tools", name), _calls(doc, name)
    if unknown := sorted({*required, *(c.tool for c in calls)} - visible_tools()):
        raise GoldenError(f"{name}: unknown tool {', '.join(unknown)}: not a model-visible catalogue tool")
    if doc["needs_tool"] != bool(calls) or (not doc["needs_tool"] and required):
        raise GoldenError(f"{name}: needs_tool must agree with expected_calls and required_tools")
    goal: dict[str, str] | None = None
    allowed: tuple[str, ...] = ()
    if doc["kind"] == "state":
        g = doc.get("goal")
        if not isinstance(g, dict) or not g or not all(isinstance(k, str) and isinstance(v, str) for k, v in g.items()):
            raise GoldenError(f"{name}: a state task needs a goal: service name -> status")
        goal, allowed = dict(g), _strs({"allowed": doc.get("allowed", [])}, "allowed", name)
    elif _STATE_KEYS & set(doc):
        raise GoldenError(f"{name}: goal and allowed belong to state tasks only")
    return GoldenTask(doc["id"], doc["prompt"], doc["kind"], scenario, doc["split"], doc["needs_tool"], doc["qualify"],
                      required, calls, goal, allowed)


def _files(root: Path) -> list[Path]:
    return sorted(Path(root).glob("*.yaml"), key=lambda p: p.name)


def seal(root: Path) -> dict[str, str]:
    """The sha256 of every `heldout` file under `root`, by file name: what `gavel bench seal` writes to SEALED.json."""
    return {p.name: digest(p) for p in _files(root) if _parse(p).split == "heldout"}


def _check_seal(root: Path, heldout: dict[str, Path]) -> None:
    path = Path(root) / SEALED
    try:
        sealed = json.loads(path.read_text(encoding="utf-8")) if heldout or path.is_file() else {}
    except (OSError, ValueError) as exc:
        raise GoldenError(f"{SEALED} is missing or unreadable ({exc}), so heldout files cannot load") from exc
    if not isinstance(sealed, dict):
        raise GoldenError(f"{SEALED} must be a mapping of file name to sha256")
    for name, file in sorted(heldout.items()):
        if name not in sealed:
            raise GoldenError(f"{name} is missing from {SEALED}: the heldout set is not sealed")
        if sealed[name] != digest(file):
            raise GoldenError(f"{name} changed after sealing: its sha256 differs from {SEALED}")
    if extra := sorted(set(sealed) - set(heldout)):
        raise GoldenError(f"{SEALED} names {', '.join(extra)}, which is not a heldout file here")


def load_golden(split: str | None = None, *, root: Path = GOLDEN_DIR) -> list[GoldenTask]:
    """The golden tasks under `root` (by id), those of `split` when given. Every file is parsed and checked against
    the catalogue; the seal is checked whenever heldout files are asked for (`split` heldout or None)."""
    if split is not None and split not in SPLITS:
        raise GoldenError(f"split must be dev or heldout, not {split!r}")
    files = {p: _parse(p) for p in _files(root)}
    if split != "dev":
        _check_seal(root, {p.name: p for p, t in files.items() if t.split == "heldout"})
    return sorted((t for t in files.values() if split in (None, t.split)), key=lambda t: t.id)

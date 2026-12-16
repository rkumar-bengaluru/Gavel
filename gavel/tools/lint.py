"""`gavel tools lint` and `gavel tools failures` (M6 D14, design 7.5): checks of a manifest's description overlays
against the definition and the recorded results (hard errors), the §7.5 rubric (advisory smells), and the
recorded failed calls grouped as the input for hand-written overlays.

§7.5's "unit" check (units named for numeric parameters and returns) is deferred: WAM's schemas carry no unit
metadata to check against (F26). Nothing here writes a file or calls a tool."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import gavel.tools
from gavel.core import kinds
from gavel.core.events import Event, read_events
from gavel.tools.display import ENUM_TABLES
from gavel.tools.manifest import Overlay, ToolManifest, load_manifests
from gavel.tools.registry import ToolDefinition

EXAMPLES = 3  # example args kept per failure group


@dataclass(frozen=True)
class LintReport:
    errors: list[str]
    smells: list[str]


def _keys(value: Any) -> Iterator[str]:
    """Every object key anywhere in a parsed result."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


def _allowed_names(m: ToolManifest, d: ToolDefinition, key: str) -> set[str]:
    """The enum names a returns key may list: the display table the manifest maps it to and the schema's own enum."""
    names: set[str] = set()
    if m.display is not None and key in m.display.enums:
        names |= set(ENUM_TABLES[m.display.enums[key]].values())
    prop = d.input_schema.get("properties", {}).get(key)
    if isinstance(prop, dict) and isinstance(prop.get("enum"), list):
        names |= {str(v) for v in prop["enum"]}
    return names


_SMELLS = (  # (what is missing, pattern that shows it is there)
    ("no use-when line", r"\b(use (this )?(when|for)|when you)\b"),
    ("no do-not-use or sibling line", r"\b(do not use|don't use|not for|instead|rather than|see also)\b"),
    ("no example", r"\b(example|e\.g\.)"),
)
_HYPE = re.compile(r"\b(best|powerful|amazing|seamless|robust|always|never|must|critical|essential)\b", re.IGNORECASE)


def _smells(label: str, o: Overlay, d: ToolDefinition, body: str) -> list[str]:
    out = [f"{label}: {what}" for what, pattern in _SMELLS if not re.search(pattern, body, re.IGNORECASE)]
    if not body.strip():
        out.append(f"{label}: no purpose sentence")
    if not o.returns and not re.search(r"\breturns?\b", body, re.IGNORECASE):
        out.append(f"{label}: no return shape")
    out += [f"{label}: parameter {p!r} is not named" for p in d.input_schema.get("properties", {})
            if not re.search(rf"\b{re.escape(p)}\b", body)]
    out += [f"{label}: promotional or imperative wording {w!r}" for w in sorted({x.lower() for x in _HYPE.findall(body)})]
    return out


def lint_tool(m: ToolManifest, d: ToolDefinition, profile: str | None, results: Sequence[Any] = ()) -> LintReport:
    """Lint the overlay of `profile` (every declared overlay when None). Hard errors: the description's last line is
    not `Privilege: {risk}.`; a `returns` enum name outside the display table and the schema enum; a `defaults`
    value that differs from the schema default; and, given `results` (the parsed non-error results recorded for this
    tool), a `returns` key that appears in none of them. Everything else is an advisory smell."""
    errors: list[str] = []
    smells: list[str] = []
    seen = set().union(*(_keys(r) for r in results)) if results else None
    for name, o in sorted(m.description_overlays.items()):
        if profile is not None and name != profile:
            continue
        label = f"{m.tool} [{name}]"
        lines = o.description.rstrip().split("\n")
        privilege = f"Privilege: {m.risk}."
        if lines[-1].strip() != privilege:
            errors.append(f"{label}: the description must end with the line {privilege!r}")
        body = "\n".join(lines[:-1] if lines[-1].strip().startswith("Privilege:") else lines)
        for key, value in o.returns.items():
            if isinstance(value, list) and (bad := [n for n in value if n not in _allowed_names(m, d, key)]):
                errors.append(f"{label}: returns {key!r} names {', '.join(map(repr, bad))}, "
                              "outside the tool's display enums and schema enum")
            if seen is not None and key not in seen:
                errors.append(f"{label}: returns key {key!r} appears in no recorded result of this tool")
        props = d.input_schema.get("properties", {})
        for arg, value in o.defaults.items():
            schema = props.get(arg)
            if not isinstance(schema, dict) or "default" not in schema:
                errors.append(f"{label}: defaults {arg!r} has no schema default to match")
            elif schema["default"] != value:
                errors.append(f"{label}: defaults {arg!r} is {value!r}, the schema default is {schema['default']!r}")
        smells += _smells(label, o, d, body)
    return LintReport(errors, smells)


def declared_overlays() -> frozenset[str]:
    """Every overlay name a shipped manifest declares (M6b D6): what a prereg arm's `overlay` may name. The manifest
    root is read at call time, never bound by value."""
    return frozenset(name for m in load_manifests(gavel.tools.MANIFEST_ROOT).values() for name in m.description_overlays)


def run_events(run_dir: Path, warn: Callable[[str], None] | None = None) -> list[Event]:
    """The valid events of a run; FileNotFoundError (an OSError) when the folder holds no log. A log that does not
    verify (a broken hash chain) is still mined; `warn` gets one line naming the run and the reason."""
    path = Path(run_dir) / "events.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"no events.jsonl in {run_dir}")
    events, problem = read_events(path)
    if problem and warn is not None:
        warn(f"warning: {run_dir}: log does not verify ({problem}); using its valid events")
    return events


@dataclass(frozen=True)
class FailureGroup:
    tool: str
    reason: str
    field: str | None
    count: int
    examples: tuple[dict, ...]


def failures(run_dirs: Sequence[Path], warn: Callable[[str], None] | None = None) -> list[FailureGroup]:
    """The denied, pick-escalated and errored model calls of these runs, grouped by (tool, reason, field), most
    frequent first, with up to 3 distinct example args each. A denial's field comes from its decision's `finding`
    (D12), an errored call from a tool.result with is_error. Each model call counts once, under its first failure
    (a pick that the human then answers wrongly is the pick). It reads the logs and writes nothing."""
    counts: dict[tuple[str, str, str | None], int] = defaultdict(int)
    examples: dict[tuple[str, str, str | None], list[dict]] = defaultdict(list)
    for run_dir in run_dirs:
        events = run_events(run_dir, warn)
        counted: set[tuple[Any, Any]] = set()
        args = {(e.step_id, e.payload.get("call_id")): e.payload.get("args") for e in events
                if e.kind == kinds.TOOL_PROPOSED}
        failed: set[tuple[Any, Any]] = set()
        rows: list[tuple[tuple[Any, Any], str, str, str | None]] = []
        for e in events:
            p = e.payload
            if e.kind == kinds.DECISION_MADE and p.get("hook") == "pre_tool_call" and p.get("call_id") is not None \
                    and (p.get("effective") == "Deny" or (p.get("effective") == "Escalate" and p.get("finding"))):
                at = (e.step_id, p["call_id"])
                failed.add(at)
                rows.append((at, str(p.get("tool")), str(p.get("reason")), (p.get("finding") or {}).get("field")))
            elif e.kind == kinds.TOOL_RESULT and p.get("is_error") and p.get("purpose", "model_call") == "model_call":
                rows.append(((e.step_id, p.get("call_id")), str(p.get("name")), "tool_error", None))
        for at, tool, reason, field in rows:
            if at in counted or (reason == "tool_error" and at in failed):
                continue  # one count per call; a denial's result only carries its message
            counted.add(at)
            group = (tool, reason, field)
            counts[group] += 1
            ex = args.get(at)
            if isinstance(ex, dict) and ex not in examples[group] and len(examples[group]) < EXAMPLES:
                examples[group].append(ex)
    return [FailureGroup(*g, n, tuple(examples[g])) for g, n in
            sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1], kv[0][2] or ""))]


def format_args(args: dict) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=False)

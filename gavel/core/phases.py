"""The phases of a small-profile step (M6 D7-D9): how a phase answer was read, where each phase prompt sits and which
tools each phase carries (PHASE_LAYOUT), and the prompt files.

The prompt files are resources under gavel/prompts/phases/v1/, read with importlib.resources as render reads the system
prompt, so gavel.core never imports gavel.prompts (P12). PHASE_LAYOUT and every prompt file are hashed into the
fingerprint's `phase_prompts_hash` (small profiles only, P2).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from importlib import resources
from typing import TYPE_CHECKING, Literal

from gavel.core.canon import sha256_bytes, sha256_hex

if TYPE_CHECKING:
    from gavel.core.exposure import CatalogueEntry
    from gavel.models.base import ModelResponse, ToolSpec

# How a phase answer was read (D7): only the expected tokens (`strict`), found in other text (`recovered`), or not
# found at all (`failed`).
ParseStatus = Literal["strict", "recovered", "failed"]

PROMPTS = resources.files("gavel.prompts.phases.v1")

# Where each phase prompt sits and which tools the phase's request carries (D8, Owner question 10). Every phase request
# is the rendered history (the steps before this one) plus, when `prompt` names a file, that prompt as one trailing
# `user` message. `tools`: `none` (tools=()) or `core_then_exposure` (the core block in CORE_BLOCK order, then the
# step's exposure sorted by name; never shuffled, for the prefix cache).
PHASE_LAYOUT: Mapping[str, Mapping[str, str]] = {
    "category": {"prompt": "category.md", "position": "trailing_user", "tools": "none"},
    "selection": {"prompt": "selection.md", "position": "trailing_user", "tools": "none"},
    "arguments": {"prompt": "arguments.md", "position": "trailing_user", "tools": "none"},
    "single": {"prompt": "", "position": "none", "tools": "core_then_exposure"},
}


def phase_prompt(name: str) -> str:
    """A prompt file of gavel/prompts/phases/v1/, as UTF-8 text."""
    return PROMPTS.joinpath(name).read_bytes().decode("utf-8")


# The fixed nudge appended as one trailing user message to the re-ask of an omission (D9); hashed with the other prompts.
REASK = phase_prompt("reask.md")


def is_omission(phase: str, resp: ModelResponse, parse: ParseStatus | None, chosen: str | None) -> bool:
    """Whether a small model's answer omitted the call it was asked for (D9), decided from the response alone: a
    `single` response with no tool call, or a `selection` response whose parse is not `failed` but has no YES. A
    failed parse is a parse failure, not an omission, and a refusal is neither."""
    if resp.stop_reason == "refusal":
        return False
    if phase == "single":
        return not resp.tool_calls
    return phase == "selection" and parse is not None and parse != "failed" and chosen is None


def category_prompt(categories: Sequence[str]) -> str:
    """The category phase's prompt: category.md with `{categories}` replaced by one `- name` line per category, in
    the given order."""
    return phase_prompt(PHASE_LAYOUT["category"]["prompt"]).replace(
        "{categories}", "\n".join(f"- {c}" for c in categories))


def selection_prompt(candidates: Sequence[CatalogueEntry]) -> str:
    """The selection phase's prompt: selection.md with `{candidates}` replaced by one `- name: summary` line per
    candidate, in the given order (core block first, then the exposure in its logged order, D7)."""
    lines = "\n".join(f"{c.name}: {' '.join(c.summary.split())}" for c in candidates)
    return phase_prompt(PHASE_LAYOUT["selection"]["prompt"]).replace("{candidates}", lines)


_FIELD = re.compile(r"\{(name|description|schema)\}")


def arguments_prompt(spec: ToolSpec) -> str:
    """The arguments phase's prompt: arguments.md with the chosen tool's name, description and input schema, filled
    in one pass so a description that holds `{schema}` stays text."""
    fields = {"name": spec.name, "description": spec.description,
              "schema": json.dumps(spec.input_schema, ensure_ascii=True, indent=2, sort_keys=True)}
    return _FIELD.sub(lambda m: fields[m.group(1)], phase_prompt(PHASE_LAYOUT["arguments"]["prompt"]))


_YESNO = re.compile(r"\s*([A-Za-z0-9_\-]+)\s*:\s*(YES|NO)\b", re.IGNORECASE)


def parse_selection(text: str, candidates: Sequence[str]) -> tuple[str | None, tuple[str, ...], ParseStatus]:
    """Read `name: YES|NO` lines (D9): (the first YES in response order, every YES, how it was read). A line counts
    only when it starts with the pattern (F18: nothing looser) and names a candidate. `strict`: every non-empty line
    is such a line and each candidate appears exactly once; `recovered`: at least one valid line; `failed`: none."""
    valid: list[tuple[str, bool]] = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        m = _YESNO.match(ln)
        if m and m.group(1) in candidates:
            valid.append((m.group(1), m.group(2).upper() == "YES"))
    if not valid:
        return None, (), "failed"
    yes = tuple(dict.fromkeys(n for n, y in valid if y))
    names = [n for n, _ in valid]
    strict = len(valid) == len(lines) and sorted(names) == sorted(candidates)
    return (yes[0] if yes else None), yes, "strict" if strict else "recovered"


_FENCE = re.compile(r"```([A-Za-z]*)[ \t]*\r?\n?(.*?)```", re.DOTALL)


def object_candidates(text: str) -> list[str]:
    """The texts that could be a JSON object (D9, P15): every fenced ```json (or bare ```) block's content, then
    every balanced top-level `{...}` outside every fence. An object inside a fence is counted once, as its block.
    Fences of another language are neither candidates nor scanned."""
    out = [m.group(2).strip() for m in _FENCE.finditer(text) if m.group(1).lower() in ("", "json")]
    rest, depth, start, quoted, escaped = _FENCE.sub(" ", text), 0, 0, False, False
    for i, ch in enumerate(rest):
        if quoted:
            quoted, escaped = not (ch == '"' and not escaped), ch == "\\" and not escaped
        elif ch == '"' and depth:
            quoted = True
        elif ch == "{":
            depth, start = depth + 1, (i if depth == 0 else start)
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                out.append(rest[start:i + 1])
    return out


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _as_object(text: str) -> dict | None:
    try:
        obj = json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def parse_json_object(text: str) -> tuple[dict | None, ParseStatus]:
    """Read one JSON object from a model answer (D9, P15). `strict`: the stripped text is one object. `recovered`:
    exactly one candidate (object_candidates) and it parses to an object. Two or more candidates, or none that
    parses, is `failed`: the parser never picks one."""
    if (obj := _as_object(text.strip())) is not None:
        return obj, "strict"
    found = object_candidates(text)
    if len(found) == 1 and (obj := _as_object(found[0])) is not None:
        return obj, "recovered"
    return None, "failed"


def prompts_hash() -> str:
    """sha256(JCS) of PHASE_LAYOUT and the sha256 of every prompt file (*.md, by name): the fingerprint's
    `phase_prompts_hash`, so a changed prompt or layout is a different run setting."""
    files = sorted((t.name, sha256_bytes(t.read_bytes())) for t in PROMPTS.iterdir() if t.name.endswith(".md"))
    return sha256_hex({"layout": {k: dict(v) for k, v in PHASE_LAYOUT.items()}, "prompts": dict(files)})

"""Which tools a small-profile prompt shows (design 7.2, M6 D5-D7): the catalogue entry, the fixed core block, and
which core tools end the run.

Pure: it imports only gavel.core (and gavel.models types). The step driver reads the catalogue from the port, never from gavel.tools.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.core.canon import sha256_hex

if TYPE_CHECKING:
    from gavel.core.events import Event
    from gavel.core.phases import ParseStatus
    from gavel.core.ports import ToolResult
    from gavel.models.base import ToolCallReq, ToolSpec

# The gavel core, always first in a small-profile prompt, in this order, never shuffled (D7). Members the registry
# lacks are skipped (read_artifact and grep_artifact without artifacts).
CORE_BLOCK = ("escalate", "finish", "read_artifact", "grep_artifact", "search_tools", "list_category")

# The core tools of server `gavel` whose dispatched, non-error result ends the run (D5; the loop reads it).
TERMINAL = frozenset({"finish", "escalate"})

CORE_CATEGORY = "gavel"  # never a phase-1 choice: its tools are the core block, always shown
SEARCH_TOOLS = frozenset({"search_tools", "list_category"})  # results that join later exposures (F14)
CORE_ACTOR = "server:gavel"  # the actor of a result the local server `gavel` answered (not a same-named tool)
_SEPARATORS = re.compile(r"(?:[\s,]|\band\b)*", re.IGNORECASE)
_SEED_HEX = 13  # 52 bits: order_seed stays a JCS-safe integer (< 2**53), so it is logged and hashed as one


@dataclass(frozen=True)
class CatalogueEntry:
    """One visible tool, by the name the model sees (D6). `closure` holds the visible read tools exposing it brings
    (empty until Task 5); `summary` is the first sentence of `description`, the shown description (overlay when set),
    cut at 160 characters."""

    name: str
    category: str
    risk: str
    closure: tuple[str, ...]
    summary: str
    description: str


def terminal(calls: Sequence[ToolCallReq], results: Sequence[ToolResult]) -> tuple[ToolResult, str] | None:
    """The finish or escalate result that server `gavel` answered without error (origin dispatched), with the call's
    summary or reason, else None (D5). An escalate outranks a finish in the same batch, whatever their order (fail
    closed, ruling R6); otherwise the first counts. Derived from the logged calls and results, so a replay ends where
    the run did. A denied, substituted or failed terminal call ends nothing."""
    for r in sorted(results, key=lambda r: r.name != "escalate"):  # stable: batch order within each name
        if r.name in TERMINAL and r.server == "gavel" and r.origin == "dispatched" and not r.is_error:
            args = next((c.args for c in calls if c.id == r.call_id and c.name == r.name), None)
            if isinstance(text := (args or {}).get("summary" if r.name == "finish" else "reason"), str):
                return r, text
    return None


@dataclass(frozen=True)
class Exposure:
    """The non-core tools one step shows, sorted by name (the core block is shown first, apart), and why each is there:
    `closure_added` came only by a tool's closure, `search_added` by an earlier search_tools/list_category result
    (exempt from k), and `search_dropped` names a searched tool no longer in the catalogue (D7, F14)."""

    tools: tuple[str, ...]
    categories: tuple[str, ...]
    closure_added: tuple[str, ...]
    search_added: tuple[str, ...]
    search_dropped: tuple[str, ...]


def parse_categories(text: str, known: Sequence[str]) -> tuple[tuple[str, ...], ParseStatus]:
    """The first two known categories (`gavel` excluded) named in `text` as case-insensitive whole words, in order of
    first appearance, and how they were found: `strict` when the text holds only names and separators (commas,
    whitespace, "and"), `recovered` when it holds anything else, `failed` when it names none (D7)."""
    names = sorted({k.lower() for k in known} - {CORE_CATEGORY}, key=lambda k: (-len(k), k))
    if not names:
        return (), "failed"
    pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b", re.IGNORECASE)
    found = tuple(dict.fromkeys(m.group(0).lower() for m in pattern.finditer(text)))
    if not found:
        return (), "failed"
    strict = len(found) <= 2 and _SEPARATORS.fullmatch(pattern.sub(" ", text))  # a third name is cut: not strict
    return found[:2], "strict" if strict else "recovered"


def expose(
    catalogue: Sequence[CatalogueEntry], categories: Sequence[str], *, k: int, searched: Sequence[str] = ()
) -> Exposure:
    """What a step shows besides the core block (D7). For each category in answer order, then each of its tools by
    name, the tool and its closure members form a group, added whole while the non-core tools number at most k and
    skipped whole otherwise. Then each searched name still in the catalogue joins as a group, exempt from k (F14);
    each one no longer there is `search_dropped`. Closure members outside the catalogue are never shown."""
    if categories and k < 0:
        raise ValueError(f"exposure_k must be at least 0, not {k}")
    by_name = {e.name: e for e in catalogue}
    shown: dict[str, None] = {}  # insertion-ordered set: no set or hash order decides anything (D7)
    heads: set[str] = set()

    def group(entry: CatalogueEntry) -> list[str]:
        members = [entry.name, *(c for c in entry.closure if c in by_name and c not in CORE_BLOCK)]
        return [n for n in dict.fromkeys(members) if n not in shown]

    for category in categories:
        for entry in sorted((e for e in catalogue if e.category == category), key=lambda e: e.name):
            if entry.name in CORE_BLOCK:
                continue
            if len(shown) + len(new := group(entry)) <= k:
                shown.update(dict.fromkeys(new))
                heads.add(entry.name)
    added: list[str] = []
    dropped: list[str] = []
    for name in dict.fromkeys(searched):
        if name not in by_name:
            dropped.append(name)
            continue
        if name in CORE_BLOCK:
            continue  # always shown in the core block
        added.append(name)
        shown.update(dict.fromkeys(group(by_name[name])))
        heads.add(name)
    tools = tuple(sorted(shown))
    return Exposure(tools, tuple(categories), tuple(n for n in tools if n not in heads), tuple(added), tuple(dropped))


def searched_names(events: Sequence[Event], step_id: str) -> tuple[str, ...]:
    """Every tool name in a search_tools or list_category result that server `gavel` answered without error before
    step `step_id` began, in log order, each once (F14, P11). Derived from the log, so a replay re-derives it."""
    out: dict[str, None] = {}
    for e in events:
        if e.step_id == step_id:
            break
        p = e.payload
        if (e.kind != kinds.TOOL_RESULT or p.get("purpose", "model_call") != "model_call" or e.actor != CORE_ACTOR
                or p.get("name") not in SEARCH_TOOLS or p.get("origin") != "dispatched" or p.get("is_error")):
            continue
        try:
            rows = json.loads(p["text"])["tools"]
        except (KeyError, TypeError, ValueError):
            continue  # not a tool list: nothing joins (fail closed)
        if not isinstance(rows, list):
            continue
        out.update((r["name"], None) for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str))
    return tuple(out)


def core_specs(specs: Sequence[ToolSpec]) -> tuple[ToolSpec, ...]:
    """The core block's specs, in CORE_BLOCK order; members the registry lacks are skipped (D7)."""
    by_name = {s.name: s for s in specs}
    return tuple(by_name[n] for n in CORE_BLOCK if n in by_name)


def core_hash(specs: Sequence[ToolSpec]) -> str:
    """sha256(JCS) of the core block's specs, in block order (D7)."""
    return sha256_hex([s.model_dump(mode="json") for s in core_specs(specs)])


def order_seed(run_seed: int, step_id: str, phase: str) -> int:
    """The seed of one call's candidate order, from the run seed (profile sampling.seed), the step and the phase (D7).
    52 bits, so it is a JCS-safe integer; a run seed JCS cannot hash raises ValueError."""
    if type(run_seed) is not int:  # None, bool and float are refused, never coerced (fail closed)
        raise ValueError(f"the run seed must be an int, not {type(run_seed).__name__}")
    return int(sha256_hex([run_seed, step_id, phase])[:_SEED_HEX], 16)


def seeded_order(names: Sequence[str], seed: int) -> tuple[str, ...]:
    """A Fisher-Yates shuffle whose j for index i is int(sha256_hex([seed, i])[:16], 16) % (i + 1) (D7): independent
    of the Python version, PYTHONHASHSEED and `random`."""
    out = list(names)
    for i in range(len(out) - 1, 0, -1):
        j = int(sha256_hex([seed, i])[:16], 16) % (i + 1)
        out[i], out[j] = out[j], out[i]
    return tuple(out)


def rotated_order(names: Sequence[str], target: str, position: int) -> tuple[str, ...]:
    """`names` with `target` moved to index `position` (0-based) and the others in their given order (D7,
    `rotate:<n>:<tool>`, R39). A target not in `names` or a position past the end raises ValueError (fail closed)."""
    rest = [n for n in names if n != target]
    if target not in names or not 0 <= position <= len(rest):
        raise ValueError(f"cannot place {target!r} at position {position} of {len(names)} candidates")
    return (*rest[:position], target, *rest[position:])


def completeness(exposed: Iterable[str], required: Iterable[str]) -> float:
    """|exposed & required| / |required|, and 1.0 when nothing is required (D7, completeness@k)."""
    need = frozenset(required)
    return len(need & frozenset(exposed)) / len(need) if need else 1.0

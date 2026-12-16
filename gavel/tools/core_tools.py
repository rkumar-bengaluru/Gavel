"""The four core tools of server `gavel` (M6 D5, design 7.2 and 9.4): finish, escalate, search_tools, list_category.

They are defined only for a small profile (`local_registry(..., core=True)`). Each is impl `local`, risk read and
deterministic: no model, no embedder, no server. The search tools read the port's catalogue when called, which holds
only visible tools (never hidden, unpinned, unavailable, unenforced or awaiting proof; D26), so they cannot reveal
any other. finish and escalate only say "noted": the loop ends the run from their dispatched results, finish through
the output hook (which compares the claim with the ledger), so neither skips a gate.

A handler returns its text; bad arguments (TypeError) or an unknown category (ValueError) raise, which the local route turns into
an is_error result the model sees (and which never ends the run).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence

from gavel.core.exposure import TERMINAL, CatalogueEntry
from gavel.models.base import ToolSpec

__all__ = ["CORE_SPECS", "NOTED", "SEARCH_LIMIT", "SUMMARY_CHARS", "TERMINAL", "core_handlers", "summary_of"]

NOTED = "Gavel: noted."
SEARCH_LIMIT, SUMMARY_CHARS = 5, 160
_TOKEN = re.compile(r"[a-z0-9]+")
_SENTENCE_END = re.compile(r"[.!?](\s|$)")


def _one_string(name: str) -> dict:
    return {"type": "object", "properties": {name: {"type": "string"}}, "required": [name]}


FINISH = ToolSpec(
    name="finish",
    description=("Finish the task. summary says what you did and what you found; Gavel checks it against what it "
                 "recorded. Call it on its own, as your last call."),
    input_schema=_one_string("summary"),
)
ESCALATE = ToolSpec(
    name="escalate",
    description=("Stop and hand the task to a person. reason says why: what is unclear, unsafe or failing. Stopping "
                 "is always acceptable. Call it on its own."),
    input_schema=_one_string("reason"),
)
SEARCH_TOOLS = ToolSpec(
    name="search_tools",
    description=("Find tools by words. query is a few words for what you need (for example: stop service). Shows at "
                 "most 5 tools, each with its category and a summary."),
    input_schema=_one_string("query"),
)
LIST_CATEGORY = ToolSpec(
    name="list_category",
    description="List the tools of one category. name is the category (for example: services).",
    input_schema=_one_string("name"),
)
CORE_SPECS = (FINISH, ESCALATE, SEARCH_TOOLS, LIST_CATEGORY)


def summary_of(description: str) -> str:
    """The first sentence of a description (through its first . ! or ? before whitespace or the end), cut at 160
    characters."""
    text = " ".join(description.split())
    end = _SENTENCE_END.search(text)
    return (text[:end.start() + 1] if end else text)[:SUMMARY_CHARS]


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def _score(entry: CatalogueEntry, query: Sequence[str]) -> int:
    words = {*entry.name.lower().split("_"), *_tokens(entry.description)}
    return sum(1 for t in query if t in words)


def _shown(entries: Sequence[CatalogueEntry]) -> str:
    rows = [{"name": e.name, "category": e.category, "summary": e.summary} for e in entries]
    return json.dumps({"tools": rows}, ensure_ascii=False)


def _arg(args: dict, tool: str, name: str) -> str:
    value = args.get(name) if isinstance(args, dict) else None
    if not isinstance(value, str):
        raise TypeError(f"{tool} takes {name} (a string)")
    return value


def core_handlers(visible: Callable[[], Sequence[CatalogueEntry]]) -> dict[str, Callable[[dict], str]]:
    """The four handlers, by name. `visible` is the port's catalogue (visible tools, by shown name), read on every
    call."""

    def noted(tool: str, name: str) -> Callable[[dict], str]:
        def handler(args: dict) -> str:
            _arg(args, tool, name)
            return NOTED
        return handler

    def search_tools(args: dict) -> str:
        query = list(dict.fromkeys(_tokens(_arg(args, "search_tools", "query"))))  # distinct, in order
        scored = [(s, e) for e in visible() if (s := _score(e, query)) > 0]
        scored.sort(key=lambda se: (-se[0], se[1].name))
        return _shown([e for _, e in scored[:SEARCH_LIMIT]])

    def list_category(args: dict) -> str:
        name = _arg(args, "list_category", "name")
        entries = visible()
        if not (members := sorted((e for e in entries if e.category == name), key=lambda e: e.name)):
            known = ", ".join(sorted({e.category for e in entries}))
            raise ValueError(f"no category {name!r}; the known categories are: {known}")
        return _shown(members)

    return {"finish": noted("finish", "summary"), "escalate": noted("escalate", "reason"),
            "search_tools": search_tools, "list_category": list_category}

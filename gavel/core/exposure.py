"""Which tools a small-profile prompt shows (design 7.2, M6 D5-D7): the catalogue entry, the fixed core block, and
which core tools end the run.

Pure: it imports only gavel.core (and gavel.models types). The step driver reads the catalogue from the port, never from gavel.tools.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gavel.core.ports import ToolResult
    from gavel.models.base import ToolCallReq

# The gavel core, always first in a small-profile prompt, in this order, never shuffled (D7). Members the registry
# lacks are skipped (read_artifact and grep_artifact without artifacts).
CORE_BLOCK = ("escalate", "finish", "read_artifact", "grep_artifact", "search_tools", "list_category")

# The core tools of server `gavel` whose dispatched, non-error result ends the run (D5; the loop reads it).
TERMINAL = frozenset({"finish", "escalate"})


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

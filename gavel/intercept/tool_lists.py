"""tools/list_changed, applied at one fixed point: the start of the next tool batch (design 10.3, Task 13).

McpTransport's on_list_changed only marks the server dirty (`mark`). At the start of `tool_batch`, before any
gate runs, the Pipeline asks `due(step_id)` for the definitions to apply and logs one tools.listed per server.
The notification may reach the client after the call's response (the SDK runs the handler in its own task),
so a change is applied at the next batch after it arrives, never in the middle of one.

In replay nothing is listed: the recorded tools.listed events of the same step are applied instead.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.tools.registry import ToolDefinition

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event


@dataclass(frozen=True)
class ListChange:
    """One server's definitions to apply now, and what its tools.listed adds to the registry's payload."""

    server: str
    impl: str | None  # None: keep the impl the registry already records for the server
    definitions: list[ToolDefinition]
    extra: dict = field(default_factory=dict)  # {"error": ...} when a re-list failed


class ToolLists:
    def __init__(
        self,
        lister: Callable[[str], Awaitable[list[ToolDefinition]]],
        recorded: Sequence[Event] | None = None,
        recorded_blobs: BlobStore | None = None,
    ) -> None:
        self._lister = lister  # McpTransport.list: it lists, it never calls a tool
        self.recorded = tuple(recorded or ())
        self.recorded_blobs = recorded_blobs
        self.dirty: set[str] = set()

    def mark(self, server: str) -> None:
        """on_list_changed: note the server; nothing is listed here."""
        self.dirty.add(server)

    async def due(self, step_id: str | None, *, replay: bool) -> list[ListChange]:
        if replay:
            return self._recorded(step_id)
        servers = sorted(self.dirty)
        self.dirty.clear()  # before listing: a notification heard while listing is applied at the next batch
        out = []
        for server in servers:
            try:
                out.append(ListChange(server, None, await self._lister(server)))
            except Exception as exc:  # noqa: BLE001 - unlistable: drop its definitions, so none is offered (fail closed)
                out.append(ListChange(server, None, [], {"error": f"{type(exc).__name__}: {exc}"}))
        return out

    def _recorded(self, step_id: str | None) -> list[ListChange]:
        """The recording's mid-run tools.listed of this step (startup ones have no step_id)."""
        if step_id is None:
            return []
        out = []
        for e in self.recorded:
            if e.kind != kinds.TOOLS_LISTED or e.step_id != step_id:
                continue
            if self.recorded_blobs is None:
                raise RuntimeError("replay of a mid-run tools.listed needs the recording's blob store")
            defs = [ToolDefinition(**d) for d in self.recorded_blobs.get_json(e.blobs["definitions"])]
            extra = {"error": e.payload["error"]} if "error" in e.payload else {}
            out.append(ListChange(e.payload["server"], e.payload["impl"], defs, extra))
        return out

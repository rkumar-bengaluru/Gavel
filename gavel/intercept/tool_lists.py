"""tools/list_changed, applied at one fixed point: the start of the next tool batch (design 10.3, Task 13).

McpTransport's on_list_changed only marks the server dirty (`mark`). At the start of `tool_batch`, before any
gate runs, the Pipeline asks `due(step_id)` for the definitions to apply and logs one tools.listed per server.
The notification may reach the client after the call's response (the SDK runs the handler in its own task),
so a change is applied at the next batch after it arrives, never in the middle of one.

A change heard while a batch is dispatching cannot wait for the next batch: a later call of that batch to the
same server is refused (`refuses`, decision tool_list@1 "tool_list_changed"), and the next batch re-lists and
ToolPin decides. Calls already in flight (a concurrent read batch) cannot be stopped; their server answers.

In replay nothing is listed and no notification arrives: the recorded startup tools.listed fill the registry
(`startup`), the recorded tools.listed events of the same step are applied, and exactly the recorded tool_list@1
refusals are reproduced, each at the call it refused (never a new one).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.tools.registry import ToolDefinition

REFUSAL_ID = "tool_list@1"
REFUSAL_REASON = "tool_list_changed"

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
        self._refusals = self._recorded_refusals()

    def _recorded_refusals(self) -> set[tuple[str | None, str]]:
        """(step_id, call_id) of each call the recording refused. The refusal's decision.made carries no call_id,
        so the call is the one whose model_call tool.result, in that step, is the refusal's harness-made answer to
        the same tool. Matching by call_id, never by (tool, args_hash), tells apart two calls a human edit made
        identical."""
        denied = {
            (e.step_id, e.payload.get("tool"))
            for e in self.recorded
            if e.kind == kinds.DECISION_MADE and e.payload.get("interceptor") == REFUSAL_ID
        }
        return {
            (e.step_id, e.payload["call_id"])
            for e in self.recorded
            if e.kind == kinds.TOOL_RESULT
            and isinstance(e.payload.get("call_id"), str)
            and e.payload.get("purpose") == "model_call"
            and e.payload.get("origin") == "harness"
            and e.payload.get("text") == f"error: {REFUSAL_REASON}"
            and (e.step_id, e.payload.get("name")) in denied
        }

    def mark(self, server: str) -> None:
        """on_list_changed: note the server; nothing is listed here."""
        self.dirty.add(server)

    def refuses(self, server: str | None, step_id: str | None, call_id: str, *, replay: bool) -> bool:
        """Refuse a call about to dispatch to a server whose tool list changed since this batch was gated.
        Replay refuses only where the recording did: each recorded refusal once, matched by step and call_id."""
        if not replay:
            return server is not None and server in self.dirty
        if (step_id, call_id) in self._refusals:
            self._refusals.discard((step_id, call_id))
            return True
        return False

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

    def startup(self, servers: set[str]) -> list[ListChange]:
        """Replay's agent_startup: the recording's startup tools.listed (no step_id) of these servers, in order."""
        return self._listed(None, servers)

    def _recorded(self, step_id: str | None) -> list[ListChange]:
        """The recording's mid-run tools.listed of this step (startup ones have no step_id)."""
        return [] if step_id is None else self._listed(step_id)

    def _listed(self, step_id: str | None, servers: set[str] | None = None) -> list[ListChange]:
        out = []
        for e in self.recorded:
            if e.kind != kinds.TOOLS_LISTED or e.step_id != step_id:
                continue
            if servers is not None and e.payload.get("server") not in servers:
                continue
            if self.recorded_blobs is None:
                raise RuntimeError("replay of a recorded tools.listed needs the recording's blob store")
            defs = [ToolDefinition(**d) for d in self.recorded_blobs.get_json(e.blobs["definitions"])]
            extra = {"error": e.payload["error"]} if "error" in e.payload else {}
            out.append(ListChange(e.payload["server"], e.payload["impl"], defs, extra))
        return out

"""tools/list_changed, applied at one fixed point: the start of the next tool batch (design 10.3, Task 13).

The MCP transport's on_list_changed only marks the server dirty (`mark`). At the start of `tool_batch`, before any
gate runs, the Pipeline calls `apply`: it lists what is `due(step_id)` and logs one tools.listed per server.
The notification may reach the client after the call's response (the SDK runs the handler in its own task),
so a change is applied at the next batch after it arrives, never in the middle of one.

A change heard while a batch is dispatching cannot wait for the next batch: a later call of that batch to the
same server is refused (`refuses`, decision tool_list@1 "tool_list_changed"), and the next batch re-lists and
ToolPin decides. Calls already in flight (a concurrent read batch) cannot be stopped; their server answers.

In replay nothing is listed and no notification arrives: the recorded startup tools.listed fill the registry
(`startup`), the recorded tools.listed events of the same step are applied, and exactly the recorded tool_list@1
refusals are reproduced, each at the call it refused (never a new one).

A re-list that changes another server's clashes logs that server's tools.listed again right after (M4a C18), so
every server's last tools.listed names the clash. Replay re-logs these from the recording and adds none.

Restarts come first (`restart`, M4b-1 D16): a server whose call timed out is restarted by the transport at the batch
boundary, and its tools.listed carries `"restarted": true, "restart_reason": "unresponsive"`. Replay restarts
nothing: it applies the recorded restarted tools.listed of the step (with the re-logs right after them).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.tools.registry import ToolDefinition

REFUSAL_ID = "tool_list@1"
REFUSAL_REASON = "tool_list_changed"
RESTARTED = {"restarted": True, "restart_reason": "unresponsive"}  # D16: what a restart's tools.listed adds
_EXTRA = ("error", "restarted", "restart_reason")  # the tools.listed keys a ListChange carries in `extra`

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event
    from gavel.tools.registry import ToolRegistry


@dataclass(frozen=True)
class ListChange:
    """One server's definitions to apply now, and what its tools.listed adds to the registry's payload."""

    server: str
    impl: str | None  # None: keep the impl the registry already records for the server
    definitions: list[ToolDefinition]
    extra: dict = field(default_factory=dict)  # {"error": ...} when a re-list failed; RESTARTED for a restart


class ToolLists:
    def __init__(
        self,
        lister: Callable[[str], Awaitable[list[ToolDefinition]]],
        recorded: Sequence[Event] | None = None,
        recorded_blobs: BlobStore | None = None,
        *,
        needs_restart: Callable[[str | None], list[str]] = lambda step_id: [],
        restarter: Callable[[str], Awaitable[list[ToolDefinition]]] | None = None,
    ) -> None:
        self._lister = lister  # the MCP transport's list: it lists, it never calls a tool
        # D16: the MCP transport's needs_restart and restart (replay's in replay), bound: never the transport
        self._needs_restart, self._restarter = needs_restart, restarter
        self.recorded = tuple(recorded or ())
        self.recorded_blobs = recorded_blobs
        self.dirty: set[str] = set()
        self._refusals = self._recorded_refusals()

    def _recorded_refusals(self) -> set[tuple[str | None, str]]:
        """(step_id, call_id) of each call the recording refused: the tool_list@1 decisions carry their call_id."""
        return {
            (e.step_id, e.payload["call_id"])
            for e in self.recorded
            if e.kind == kinds.DECISION_MADE
            and e.payload.get("interceptor") == REFUSAL_ID
            and isinstance(e.payload.get("call_id"), str)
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

    async def restart(
        self, registry: ToolRegistry, append: Callable[..., Awaitable[object]], blobs: BlobStore,
        step_id: str | None, *, replay: bool,
    ) -> list[tuple[str, bool]]:
        """D16: restart each server marked unresponsive and log its tools.listed with RESTARTED (a restart that fails
        drops the server's definitions and logs the error: fail closed; its old process was stopped all the same).
        Replay asks the RecordedTransport which servers the recording restarted at this step and applies those
        tools.listed. Returns (server, came_back) for each restarted server, for the Pipeline's after_restart."""
        servers = self._needs_restart(step_id)  # replay: the recording's restarts of this step
        if replay:
            changes = self._restart_group(step_id) if servers else []
        else:
            changes = []
            for server in servers:
                try:
                    if self._restarter is None:
                        raise RuntimeError("no restarter")
                    changes.append(ListChange(server, None, await self._restarter(server), dict(RESTARTED)))
                except Exception as exc:  # noqa: BLE001 - it did not come back: nothing of it is offered
                    changes.append(ListChange(server, None, [], {**RESTARTED, "error": f"{type(exc).__name__}: {exc}"}))
        await self.apply(registry, append, blobs, step_id, replay=replay, changes=changes)
        return [(c.server, "error" not in c.extra) for c in changes if c.extra.get("restarted")]

    async def apply(
        self, registry: ToolRegistry, append: Callable[..., Awaitable[object]], blobs: BlobStore,
        step_id: str | None, *, replay: bool, changes: list[ListChange] | None = None,
    ) -> None:
        """Apply the due changes (or `changes`) and log one tools.listed each through `append`. Live, a change that
        moves another server's clashes re-logs that server right after it, unless that server is itself due later
        (C18)."""
        def clashes() -> dict[str, list[str]]:
            return {server: registry.listed_server(server)[0]["clashes"] for server in sorted(registry.impls)}

        if changes is None:
            changes = await self.due(step_id, replay=replay)
        for i, change in enumerate(changes):
            before, skip = clashes(), {c.server for c in changes[i:]}  # itself, and the servers due later
            impl = change.impl if change.impl is not None else registry.impls[change.server]
            registry.set_definitions(change.server, change.definitions, impl=impl)
            # replay: the recording's re-logs are among its own changes, so none is added
            moved = [] if replay else [s for s, c in clashes().items() if s not in skip and c != before.get(s)]
            for server, extra in [(change.server, change.extra), *((s, {}) for s in moved)]:
                payload, defs = registry.listed_server(server)
                await append(kinds.TOOLS_LISTED, payload | extra, step_id=step_id, blobs={"definitions": blobs.put_json(defs)})

    def startup(self, servers: set[str]) -> list[ListChange]:
        """Replay's agent_startup: the recording's startup tools.listed (no step_id) of these servers, in order."""
        return self._listed(None, servers)

    def _recorded(self, step_id: str | None) -> list[ListChange]:
        """The recording's mid-run tools.listed of this step (startup ones have no step_id), but its restarts."""
        if step_id is None:
            return []
        group = {e.seq for e in self._restart_events(step_id)}
        return [self._change(e) for e in self._events(step_id) if e.seq not in group]

    def _restart_group(self, step_id: str | None) -> list[ListChange]:
        return [self._change(e) for e in self._restart_events(step_id)]

    def _restart_events(self, step_id: str | None) -> list[Event]:
        """The recording's restarted tools.listed of this step, each with the re-logs (C18) written right after it."""
        out: list[Event] = []
        for e in self._events(step_id):
            if e.payload.get("restarted") is True or (out and e.seq == out[-1].seq + 1):
                out.append(e)
        return out

    def _events(self, step_id: str | None, servers: set[str] | None = None) -> list[Event]:
        return [e for e in self.recorded if e.kind == kinds.TOOLS_LISTED and e.step_id == step_id
                and (servers is None or e.payload.get("server") in servers)]

    def _listed(self, step_id: str | None, servers: set[str] | None = None) -> list[ListChange]:
        return [self._change(e) for e in self._events(step_id, servers)]

    def _change(self, e: Event) -> ListChange:
        if self.recorded_blobs is None:
            raise RuntimeError("replay of a recorded tools.listed needs the recording's blob store")
        defs = [ToolDefinition(**d) for d in self.recorded_blobs.get_json(e.blobs["definitions"])]
        extra = {k: e.payload[k] for k in _EXTRA if k in e.payload}
        return ListChange(e.payload["server"], e.payload["impl"], defs, extra)

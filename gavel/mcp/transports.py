"""The transports that hold no session (design 4.10; global constraints: dispatch.py's overflow home).

LocalToolTransport runs the in-process functions of the local servers (toy, and Gavel's artifact tools); RoutingTransport routes a call by server. Only the
Dispatcher (gavel/mcp/dispatch.py) calls them: nothing outside gavel/mcp holds one but the Pipeline, which hands
them to its Dispatcher. ServerBook is McpTransport's per-server bookkeeping, which needs no SDK (M4b-1 P22).
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from gavel.intercept.contract import TransportResult, result_text

if TYPE_CHECKING:
    from gavel.tools.servers import ServerSpec

MAX_RESTARTS = 1  # D16: at most one restart per server per run


class ServerBook:
    """McpTransport's bookkeeping for each server, kept out of dispatch.py (no SDK, no session, no process):

    - specs: the ServerSpecs by name; exited: the servers that are gone (process ended, stdout closed, stopped);
    - faults: one future per call in flight (a line the SDK cannot parse carries no request id, so a transport fault
      fails every call then in flight on that server: any of them may be the one it answered);
    - unresponsive and restarts (D16, F15): only a timeout marks a server unresponsive, and the transport restarts it
      at the next batch boundary, at most MAX_RESTARTS times; one more timeout marks it exited instead."""

    def __init__(self) -> None:
        self.specs: dict[str, ServerSpec] = {}
        self.exited: set[str] = set()
        self.faults: dict[str, set[asyncio.Future[Exception]]] = {}
        self.unresponsive: set[str] = set()
        self.restarts: dict[str, int] = {}

    def timed_out(self, server: str) -> bool:
        """A call to the server timed out (F15: the only trigger). True when its restart is used up: it is exited
        now, and the caller stops it."""
        if self.restarts.get(server, 0) >= MAX_RESTARTS:
            self.unresponsive.discard(server)
            self.exited.add(server)
            return True
        self.unresponsive.add(server)
        return False

    def needs_restart(self) -> list[str]:
        """The servers to restart at the next batch boundary, by name (an exited one is not restarted)."""
        return sorted(s for s in self.unresponsive if s not in self.exited)

    def take_restart(self, server: str) -> bool:
        """Spend the server's restart; False when it was used up already (the server is then exited)."""
        self.unresponsive.discard(server)
        if self.restarts.get(server, 0) >= MAX_RESTARTS:
            self.exited.add(server)
            return False
        self.restarts[server] = self.restarts.get(server, 0) + 1
        return True


class ToolTransport(Protocol):
    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult: ...


class LocalToolTransport:
    """M2 transport: in-process functions by tool name. M3 adds the MCP session beside it, here only."""

    def __init__(self, tools: Mapping[str, Callable[[dict], Any]]) -> None:
        self._tools = dict(tools)

    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        try:  # timeout_s is ignored: an in-process function is not a server that can hang (5.8)
            fn = self._tools.get(name)
            if fn is None:
                raise LookupError(f"unknown tool '{name}'")
            out = fn(args)
            if inspect.isawaitable(out):
                out = await out
        except Exception as exc:  # noqa: BLE001 - a tool's failure is its result, as the model sees it
            return TransportResult(f"error: {type(exc).__name__}: {exc}", True, {})
        # A local tool that writes its own text (the artifact tools, C10) returns it whole; any other value is JSON.
        return out if isinstance(out, TransportResult) else result_text(out)


class RoutingTransport:
    """Routes a call by server: the toy server to the local transport, each ServerSpec.name to MCP.

    The default route (the local transport) serves only servers that default_for accepts: the Pipeline
    passes "the registry records this server as impl local", so a call judged under an MCP server that
    has no route never reaches a same-named local function (fail closed). The Dispatcher asks routes()
    before it writes tool.dispatched and refuses an unrouted call as no_transport.
    """

    def __init__(
        self,
        routes: Mapping[str, ToolTransport],
        default: ToolTransport | None = None,
        default_for: Callable[[str], bool] | None = None,
    ) -> None:
        self._routes = dict(routes)
        self._default = default
        self._default_for = default_for or (lambda _server: False)

    def _route(self, server: str) -> ToolTransport | None:
        if server in self._routes:
            return self._routes[server]
        return self._default if self._default is not None and self._default_for(server) else None

    def routes(self, server: str) -> bool:
        return self._route(server) is not None

    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        route = self._route(server)
        if route is None:  # the Dispatcher refuses before this; never run anything for an unrouted server
            raise LookupError(f"no transport for server '{server}'")
        return await route.call(server, name, args, dispatched_seq=dispatched_seq, timeout_s=timeout_s)

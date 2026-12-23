"""The only path to tool execution (design 4.10).

Nothing outside gavel/intercept/pipeline.py imports this module at runtime. The Dispatcher runs a tool
only for a ticket the Pipeline minted (HMAC under a key only the Pipeline holds), once, for exactly the
args hash the gate chain allowed, and with a live single-use approval token when one was required.

The MCP client session is built here and never leaves this module: McpTransport holds it privately and
hands out only ToolDefinitions and TransportResults. The session-less transports (LocalToolTransport,
RoutingTransport) live in gavel/mcp/transports.py and are re-exported here, the Pipeline's one import of gavel.mcp.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import math
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, Any

import anyio
from mcp import ClientSession, MCPError, StdioServerParameters, stdio_client
from mcp.server import NotificationOptions
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT, PaginatedRequestParams, ToolListChangedNotification

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ledger import intent_key
from gavel.intercept.contract import ACTOR, DispatchRefused, Hook, ReplayDivergence, TransportResult
from gavel.mcp.checks import INTERCEPTOR_ID, check_ticket, host_refusal, refusal_payload
from gavel.mcp.confirm import check_unbuffered, run_confirm_flow
from gavel.mcp.limits import (
    ServerError,
    _errlog,
    _harness_read_allowed,
    _leaf,
    _protocol_error,
    _watched,
    call_deadline_s,
)
from gavel.mcp.transports import (  # noqa: F401 - re-export
    MAX_RESTARTS,
    LocalToolTransport,
    RoutingTransport,
    ServerBook,
    ToolTransport,
)
from gavel.tools.host_mode import host_args_ok, sendable
from gavel.tools.manifest import ToolKey
from gavel.tools.registry import ToolDefinition
from gavel.tools.servers import ARG_GUARDED_IMPLS, WINSIM_MODULE, target_launch_ok

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event, EventLog
    from gavel.core.ledger import LedgerHook
    from gavel.intercept.contract import ApprovalToken, ToolCall
    from gavel.intercept.tickets import DispatchTicket
    from gavel.mcp.recorded import RecordedTransport
    from gavel.tools.manifest import ToolManifest
    from gavel.tools.servers import ServerSpec

# Starting an interpreter and listing tools is not a tool call: it gets at least this long, whatever
# the spec's call_timeout_s.
OPEN_TIMEOUT_S = 30.0
MAX_LIST_PAGES = 100  # a tools/list that keeps paginating is an error (a fail-closed re-list), never a hang


class McpTransport:
    """The MCP client side: one stdio (or, in tests, in-process) session per ServerSpec.

    Each server has its own supervisor task, which enters that server's transport and session on its own
    AsyncExitStack and exits them when told to stop, so no context manager (no anyio cancel scope) is entered in one
    task and exited in another (F15). The SDK's stdio client kills the server's process tree when its context exits
    (a Job Object on Windows). A server that exited stays exited: every call to it says so. A server whose call timed
    out is restarted at the next batch boundary (`needs_restart`, `restart`; D16), once per run.
    """

    def __init__(self, on_list_changed: Callable[[str], None] | None = None) -> None:
        self.on_list_changed = on_list_changed
        self._book = ServerBook()  # specs, exited, faults, restarts (gavel/mcp/transports.py, P22)
        self._sessions: dict[str, ClientSession] = {}
        self._supervisors: dict[str, asyncio.Task[None]] = {}
        self._ready: dict[str, asyncio.Future[None]] = {}
        self._stops: dict[str, asyncio.Event] = {}

    @classmethod
    def for_run(
        cls,
        run_mode: str,
        on_list_changed: Callable[[str], None],
        recorded: Sequence[Event] | None,
        blobs: BlobStore | None,
        replayed: Sequence[Event],
    ) -> McpTransport | RecordedTransport:
        """The Pipeline's transport side: live and bench runs talk to the servers; a replay talks to none, and
        gets the RecordedTransport (gavel/mcp/recorded.py), which serves every transport call, MCP and local,
        from the recording. replayed is the replay's own log (the purpose of each call it makes)."""
        if run_mode == "replay":
            from gavel.mcp.recorded import RecordedTransport

            return RecordedTransport(recorded or (), blobs, replayed=replayed)
        return cls(on_list_changed=on_list_changed)

    async def open(self, specs: Iterable[ServerSpec]) -> dict[str, list[ToolDefinition]]:
        """Start and initialise every server, one after another, then list each one's tools."""
        specs = list(specs)
        if self._supervisors:
            raise RuntimeError("McpTransport is already open")
        if len({s.name for s in specs}) != len(specs):
            raise ValueError("server names must be unique")
        self._book.specs = {s.name: s for s in specs}
        try:
            for spec in specs:
                await self._start(spec)
            return {s.name: await self.list(s.name) for s in specs}
        except BaseException:
            await self.close()
            raise

    async def _start(self, spec: ServerSpec) -> None:
        """Launch the server under its own supervisor task and wait until it is initialised (ServerError if not)."""
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._ready[spec.name], self._stops[spec.name] = ready, asyncio.Event()
        task = self._supervisors[spec.name] = asyncio.create_task(self._supervise(spec, ready, self._stops[spec.name]))
        await asyncio.wait({ready, task}, return_when=asyncio.FIRST_COMPLETED)
        if not ready.done():
            exc = None if task.cancelled() else task.exception()
            leaf = _leaf(exc)
            what = str(leaf) if isinstance(leaf, ServerError) else f"{type(leaf).__name__}: {leaf}"
            raise ServerError(f"server failed to start: {what}") from exc

    async def _supervise(self, spec: ServerSpec, ready: asyncio.Future[None], stop: asyncio.Event) -> None:
        try:
            async with AsyncExitStack() as stack:
                read, write = await stack.enter_async_context(_watched(_streams(spec), self._book.exited.add, spec.name))
                session = await stack.enter_async_context(
                    ClientSession(read, write, message_handler=self._message_handler(spec.name))
                )
                limit = max(spec.call_timeout_s, OPEN_TIMEOUT_S)
                try:
                    with anyio.fail_after(limit):
                        await session.initialize()  # handshake era (2025-11-25): list_changed is delivered
                except TimeoutError as exc:
                    raise ServerError(f"initialize timed out after {limit} s") from exc
                self._sessions[spec.name] = session
                self._book.exited.discard(spec.name)
                ready.set_result(None)
                await stop.wait()
        except Exception:
            if ready.done() and not stop.is_set():  # a crash once running: fail closed, all exited and stopped (C18)
                self._book.exited.update(self._book.specs)
                for event in self._stops.values():
                    event.set()
            raise
        finally:
            self._book.exited.add(spec.name)

    def _message_handler(self, server: str) -> Callable[[Any], Awaitable[None]]:
        async def handle(message: Any) -> None:
            if isinstance(message, Exception):  # a transport fault, e.g. a line the SDK cannot parse
                for fault in self._book.faults.get(server, ()):
                    if not fault.done():
                        fault.set_result(message)
            elif isinstance(message, ToolListChangedNotification) and self.on_list_changed is not None:
                self.on_list_changed(server)

        return handle

    def exited(self, server: str) -> bool:
        """Whether the server is gone: its process ended, its stdout closed, or the transport was closed."""
        return self._session(server) is None

    def _session(self, server: str) -> ClientSession | None:
        task = self._supervisors.get(server)
        if server in self._book.exited or task is None or task.done():
            return None
        return self._sessions.get(server)

    def needs_restart(self, step_id: str | None = None) -> list[str]:
        """The servers a timeout marked unresponsive since the last batch boundary (F15; step_id is replay's)."""
        return self._book.needs_restart()

    async def restart(self, server: str) -> list[ToolDefinition]:
        """D16: stop the server (its own supervisor task exits its stack; the SDK kills its process tree), launch it
        again through the same checked path (_streams), initialise it and list its tools. ServerError when its one
        restart is used up (it is stopped all the same) or it does not come back: it is then stopped and exited."""
        allowed = self._book.take_restart(server)
        await self._stop_server(server)
        if not allowed:
            raise ServerError(f"server '{server}': restart limit reached")
        try:
            await self._start(self._book.specs[server])
            return await self.list(server)
        except BaseException:
            await self._stop_server(server)  # relaunched but unlistable: never left running half-open
            raise

    async def _stop_server(self, server: str) -> None:
        self._book.exited.add(server)
        task = self._supervisors.get(server)
        if task is None:
            return
        self._stops[server].set()
        if not task.done() and not self._ready[server].done():
            task.cancel()  # still starting: do not wait out initialize
        await asyncio.gather(task, return_exceptions=True)  # a server that died is reported by its calls, not here

    def _timed_out(self, server: str, result: TransportResult) -> TransportResult:
        if self._book.timed_out(server):  # its one restart is used up: exited, and stopped by its own task
            self._stops[server].set()
        return result

    async def list(self, server: str) -> list[ToolDefinition]:
        """The server's tools/list, every page, as ToolDefinitions."""
        session = self._session(server)
        if session is None:
            raise ServerError(f"server '{server}' exited")
        out: list[ToolDefinition] = []
        cursor: str | None = None
        try:
            for _ in range(MAX_LIST_PAGES):
                params = PaginatedRequestParams(cursor=cursor) if cursor else None
                res = await asyncio.wait_for(session.list_tools(params=params), self._open_timeout(server))
                for t in res.tools:
                    ann = t.annotations.model_dump(mode="json", by_alias=True, exclude_none=True) if t.annotations else None
                    out.append(ToolDefinition(server, t.name, t.description or "", t.input_schema, ann))
                cursor = res.next_cursor
                if not cursor:
                    return out
            raise ServerError(f"server '{server}': tools/list exceeded {MAX_LIST_PAGES} pages")
        except MCPError as exc:
            if exc.code == CONNECTION_CLOSED:
                self._book.exited.add(server)
            raise ServerError(f"server '{server}': mcp {exc.code}: {exc.message}") from exc
        except TimeoutError as exc:
            raise ServerError(f"server '{server}': tools/list timed out") from exc

    def _open_timeout(self, server: str) -> float:
        return max(self._book.specs[server].call_timeout_s, OPEN_TIMEOUT_S)

    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        """timeout_s (the Dispatcher's call deadline) can only shorten the spec's call_timeout_s."""
        exited = TransportResult(f"error: server '{server}' exited", True, {}, "server_exited")
        session = self._session(server)
        if session is None:
            return exited
        timeout = self._book.specs[server].call_timeout_s
        if timeout_s is not None:
            timeout = min(timeout, timeout_s)
        timed_out = TransportResult(f"error: tool call timed out after {timeout} s", True, {}, "timeout")
        fault: asyncio.Future[Exception] = asyncio.get_running_loop().create_future()
        faults = self._book.faults.setdefault(server, set())
        faults.add(fault)
        # The SDK's own read timeout cancels the call on the server; the wait's timeout is only the backstop.
        request = asyncio.ensure_future(session.call_tool(name, args, read_timeout_seconds=timeout))
        try:
            await asyncio.wait({request, fault}, timeout=timeout + 5, return_when=asyncio.FIRST_COMPLETED)
            if not request.done():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)
                if fault.done():
                    return _protocol_error(f"error: mcp parse: {type(fault.result()).__name__}")
                return self._timed_out(server, timed_out)
            res = request.result()
            text = "\n".join(c.text for c in res.content if c.type == "text")
            return TransportResult(text, bool(res.is_error), res.model_dump(mode="json", by_alias=True))
        except MCPError as exc:
            if exc.code == REQUEST_TIMEOUT:
                return self._timed_out(server, timed_out)
            if exc.code == CONNECTION_CLOSED:
                self._book.exited.add(server)
                return exited
            return _protocol_error(f"error: mcp {exc.code}: {exc.message}")
        except TimeoutError:
            return self._timed_out(server, timed_out)
        except Exception as exc:  # noqa: BLE001 - anything the SDK cannot parse (RecursionError included)
            if self._session(server) is None:
                return exited
            return _protocol_error(f"error: mcp parse: {type(exc).__name__}")
        finally:
            faults.discard(fault)
            if not request.done():  # this call was cancelled: never leave its request running
                request.cancel()

    async def close(self) -> None:
        """Exit every session and stop every server. Idempotent."""
        self._book.exited.update(self._book.specs)
        await asyncio.gather(*(self._stop_server(server) for server in list(self._supervisors)))


@asynccontextmanager
async def _streams(spec: ServerSpec) -> AsyncIterator[tuple[Any, Any]]:
    """The read and write streams of one server: a stdio child process, or (tests only) spec.inproc. A spec that
    launches nothing (replayed, or no executable) and an impl-winsim spec that does not launch WinSim are refused
    before anything starts (M4a C1)."""
    if spec.replayed:
        raise ServerError(f"server '{spec.name}' was rebuilt by replay: it launches nothing")
    if spec.inproc is not None:
        server: Any = spec.inproc
        options = server.create_initialization_options(NotificationOptions(tools_changed=True))
        async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
            tg.start_soon(server.run, srv[0], srv[1], options)
            yield client
            tg.cancel_scope.cancel()
        return
    if not spec.executable:
        raise ServerError(f"server '{spec.name}' has no executable")
    if spec.impl == "winsim" and not (spec.executable == sys.executable and spec.argv[:2] == ("-m", WINSIM_MODULE)):
        raise ServerError(f"impl 'winsim' must launch {WINSIM_MODULE}")
    if spec.impl == "actions" and not (spec.executable == sys.executable and spec.argv[:2] == (
            "-m", "gavel.windows.actions") and spec.argv[-1:] == ("--list-only",)):  # F11: here it only ever lists
        raise ServerError("impl 'actions' launches only as -m gavel.windows.actions ... --list-only")
    if spec.impl == "target" and not target_launch_ok(spec):
        raise ServerError("impl 'target' launches only a well-formed docker or ssh spec or the exact sandboxed local spec")
    params = StdioServerParameters(command=spec.executable, args=list(spec.argv), env=dict(spec.env))
    async with stdio_client(params, errlog=_errlog()) as streams:
        yield streams


class Dispatcher:
    def __init__(
        self,
        transport: ToolTransport,
        key: bytes,
        log: EventLog,
        clock: Callable[[], float],  # the approval-expiry check's clock (Pipeline's dispatch_clock)
        *,
        on_behalf_of: str = "",
        mode: str = "live",
        write: Callable[..., Awaitable[Event | None]] | None = None,
        notify: Callable[[Event], Awaitable[None]] | None = None,
        origin_run_id: str | None = None,
        read_only_servers: frozenset[str] = frozenset(),
        servers: Sequence[ServerSpec] = (),
    ) -> None:
        """write(kind, payload, *, actor=None (the harness) | "server:<name>", notify=True, step_id, parent_seq,
        approval_id) is the Pipeline's writer (Pipeline._append_as): on behalf of its principal, in its mode,
        through its per-call buffers and observers. It writes a tool.dispatched at once and syncs it. notify
        tells observers of an event written with notify=False. Without a writer (tests), events go straight to
        the log and nobody is notified. origin_run_id is the run id of intent keys (the recorded one in replay,
        D9; default the log's). read_only_servers are the read-only host mode servers (M4a C2 Lock 3): only what
        host_mode admits, with safe arguments, is ever sent to them."""
        self._transport = transport
        self._key = key
        self._log = log
        self._clock = clock
        self._on_behalf_of = on_behalf_of
        self._mode = mode
        self._write = write if write is not None else self._write_log
        self._notify = notify
        self._origin_run_id = origin_run_id if origin_run_id is not None else log.run_id
        self._used_tickets: set[str] = set()
        self._used_tokens: set[str] = set()
        self._read_only = frozenset(read_only_servers)
        self._servers = tuple(servers)  # check_ticket: where a harness action may go (D12, F4)
        # Lock 5's servers (D24', F5): derived from the specs' impls, never passed in, so no construction forgets it.
        self._arg_guarded = frozenset(sp.name for sp in self._servers if sp.impl in ARG_GUARDED_IMPLS)

    def __repr__(self) -> str:  # never reveal the key
        return "Dispatcher(<key>)"

    async def _write_log(
        self, kind: str, payload: dict[str, Any], *, actor: str | None = None, notify: bool = True, **kw: Any
    ) -> Event:
        event = self._log.append(
            kind, payload, actor=actor or ACTOR, on_behalf_of=self._on_behalf_of, mode=self._mode, **kw
        )
        if kind == kinds.TOOL_DISPATCHED:
            self._log.sync()  # durable before the call leaves the process (3.2)
        return event

    async def _append(self, kind: str, payload: dict[str, Any], ticket: DispatchTicket) -> Event | None:
        return await self._write(
            kind, payload,
            step_id=ticket.step_id if isinstance(ticket.step_id, str) else None,
            approval_id=ticket.approval_id if isinstance(ticket.approval_id, str) else None,
        )

    async def _dispatched(self, payload: dict[str, Any], **kw: Any) -> Event:
        """Write a tool.dispatched: at once, synced, never queued, observers not yet notified."""
        event = await self._write(kinds.TOOL_DISPATCHED, payload, notify=False, **kw)
        if event is None:  # a writer that queued it would break the record-before-send rule: never send
            raise RuntimeError("tool.dispatched was not written")
        return event

    async def _send_then_notify(
        self, event: Event, server: str, name: str, args: dict, timeout_s: float | None = None
    ) -> TransportResult:
        """Start the transport call, then tell observers of its tool.dispatched: nothing is awaited between
        the check and the send but the log write and sync."""
        send = asyncio.ensure_future(self._send(server, name, args, dispatched_seq=event.seq, timeout_s=timeout_s))
        try:
            if self._notify is not None:
                await asyncio.sleep(0)  # the send starts before any observer runs
                await self._notify(event)
            return await send
        finally:
            if not send.done():  # cancelled while notifying: never leave the call running unawaited
                send.cancel()

    async def harness_read(
        self, key: ToolKey, manifest: ToolManifest | None, pin_status: str, args: dict | None = None, *,
        reason: str = "startup",
    ) -> TransportResult:
        """Read from a server on the harness's own behalf (never the model's): no ticket.

        Only a tool whose manifest declares harness_read (owner decision 2; design 5.7), is a hidden read with an
        ok pin, at the moment it declares (`reason` == harness_read.at), with exactly the args it declares, each
        a str fullmatching its pattern. The read is logged as tool.dispatched and tool.result with purpose
        harness_read and its reason, so a replay serves it exactly."""
        args = {} if args is None else dict(args) if isinstance(args, dict) else None  # checked and sent: one copy
        if key[0] in self._read_only and (refused := host_refusal(key, manifest, args)) is not None:
            raise DispatchRefused(refused)  # Lock 3, before any other check (M4a C2)
        if args is None or not _harness_read_allowed(key, manifest, pin_status, args, reason):
            raise DispatchRefused("not_a_harness_read")
        server, tool = key
        if isinstance(self._transport, RoutingTransport) and not self._transport.routes(server):
            raise DispatchRefused("no_transport")
        dispatched = await self._dispatched(
            {"purpose": "harness_read", "server": server, "tool": tool, "args_hash": sha256_hex(args),
             "reason": reason}
        )
        result = await self._send_then_notify(dispatched, server, tool, args)
        await self._write(
            kinds.TOOL_RESULT,
            {
                "purpose": "harness_read",
                "server": server,
                "tool": tool,
                "text": result.text,
                "is_error": result.is_error,
                "transport_outcome": result.outcome,
                "reason": reason,
            },
            actor=f"server:{server}",
            parent_seq=dispatched.seq,
        )
        return result

    async def _refuse(
        self, reason: str, ticket: DispatchTicket, args_hash: str | None, call: ToolCall, checked_at: float | None,
        step_id: str | None,
    ) -> None:
        await self._write(kinds.DECISION_MADE, refusal_payload(reason, ticket, args_hash, call, checked_at),
                          step_id=step_id, approval_id=None)
        raise DispatchRefused(reason)

    def _check(
        self, ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None, args_hash: str | None,
        checked_at: float | None, rollback_of: ToolManifest | None = None,
    ) -> str | None:
        t = self._transport
        return check_ticket(
            ticket, call, token, args_hash, checked_at, rollback_of, key=self._key, used_tickets=self._used_tickets,
            used_tokens=self._used_tokens, run_id=self._log.run_id, read_only=self._read_only,
            routes=t.routes if isinstance(t, RoutingTransport) else None, servers=self._servers,
            arg_guarded=self._arg_guarded,
        )

    async def call(
        self, ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None, *, step_id: str | None,
        ledger: LedgerHook | None = None, timeout_s: float | None = None, rollback_of: ToolManifest | None = None,
    ) -> tuple[TransportResult, int]:
        """Run the call; returns the result the model's call gets and the seq of its tool.dispatched.

        ledger is the call's entry (Task 12b's executor opens it at requested): a refusal cancels it, a plain
        call is dispatched just before its record and send, and a confirm_id tool runs WAM's confirm flow
        (gavel/mcp/confirm.py), which advances it phase by phase. timeout_s is the server's call timeout as the
        caller knows it; every transport call gets call_deadline_s of it (5.8). rollback_of is the original call's
        manifest under a purpose="rollback" ticket (Task 13b): the action's raw result is logged as its own
        tool.result{purpose: rollback} (B1: no loop-written result exists for it, and replay serves this one)."""
        # Hash the exact object handed to the transport, so nothing can change between check and use.
        args = copy.deepcopy(call.args)
        try:
            args_hash: str | None = sha256_hex(args)
        except Exception:  # noqa: BLE001 - unhashable args never match a ticket
            args_hash = None
        # One clock reading per call, whenever the ticket carries an approval, logged where it is used (B8, C14).
        checked_at = self._clock() if isinstance(ticket.approval_id, str) else None
        reason = self._check(ticket, call, token, args_hash, checked_at, rollback_of)
        if reason is not None:
            try:  # B5: nothing was sent, so the entry closes cancelled rather than staying open
                if ledger is not None:
                    await ledger.advance("cancelled", failure_phase="pre_dispatch")
            finally:
                await self._refuse(reason, ticket, args_hash, call, checked_at, step_id)
        envelope = {"step_id": ticket.step_id if isinstance(ticket.step_id, str) else None,
                    "approval_id": ticket.approval_id if isinstance(ticket.approval_id, str) else None}
        # The intent key is the harness's (6.8), over the args the transport gets; the hook must be its entry's.
        key = intent_key(self._origin_run_id, call.name, args, envelope["approval_id"])
        if ledger is not None and ledger.key != key:  # another call's entry: refuse, and leave it untouched
            await self._refuse("intent_key_mismatch", ticket, args_hash, call, checked_at, step_id)
        confirm = call.manifest.native_gate == "confirm_id"
        if confirm:
            check_unbuffered()  # before anything is written or sent
        self._used_tickets.add(ticket.ticket_id)
        if ticket.approval_id is not None:
            self._used_tokens.add(ticket.approval_id)
        if ledger is not None:  # from here on a failure is never pre_dispatch: the record and send may follow
            if not confirm:
                await ledger.advance("dispatched")  # before the record: nothing awaits between record and send
            ledger.mark_sent()
        deadline = call_deadline_s(call.manifest, math.inf if timeout_s is None else timeout_s)
        sub_timeout = deadline if math.isfinite(deadline) else None
        # Durable before the call leaves the process: the record that it did, and the approval behind it (3.2).
        dispatched = await self._dispatched(
            {"args_hash": args_hash, "ticket_id": ticket.ticket_id, "server": call.server, "tool": call.name,
             "purpose": ticket.purpose if isinstance(ticket.purpose, str) else "model_call", "call_id": call.id,
             "intent_key": key,
             **({"token_checked_at": checked_at} if checked_at is not None else {})},
            **envelope,
        )

        async def send_sub(name: str, sub_args: dict, *, step: str, first: bool = False) -> TransportResult:
            """One confirm-flow sub-call: the first request under the call's own tool.dispatched, every other
            under its own; each raw result is logged, parented to the tool.dispatched it was sent under (B1)."""
            event = dispatched if first else await self._dispatched(
                {"purpose": "confirm_flow", "step": step, "server": call.server, "tool": name,
                 "args_hash": sha256_hex(sub_args), "ticket_id": ticket.ticket_id},
                parent_seq=dispatched.seq, **envelope,
            )
            result = await self._send_then_notify(event, call.server, name, sub_args, sub_timeout)
            await self._write(
                kinds.TOOL_RESULT,
                {"purpose": "confirm_flow", "step": step, "tool": name, "text": result.text,
                 "is_error": result.is_error, "transport_outcome": result.outcome},
                actor=f"server:{call.server}", parent_seq=event.seq, **envelope,
            )
            return result

        if confirm:
            result = await run_confirm_flow(call, args, dispatched.seq, send_sub, ledger)
        else:
            result = await self._send_then_notify(dispatched, call.server, call.name, args, sub_timeout)
        if ticket.purpose == "rollback":
            await self._write(
                kinds.TOOL_RESULT,
                {"purpose": "rollback", "call_id": call.id, "tool": call.name, "text": result.text,
                 "is_error": result.is_error, "transport_outcome": result.outcome},
                actor=None if result.harness else f"server:{call.server}", parent_seq=dispatched.seq, **envelope,
            )
        return result, dispatched.seq

    async def _send(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        reason = "read_only_host" if server in self._read_only and not sendable(server, name) else None
        if reason is None and (server in self._read_only or server in self._arg_guarded) and not host_args_ok(args):
            reason = "read_only_host_arg" if server in self._read_only else "unsafe_arg"  # Lock 5 (D24')
        if reason is not None:
            # The transport boundary (Locks 3 and 5): every sub-call path, the confirm flow's included, ends here.
            await self._write(  # a drift past _check, made visible under the tool.dispatched it was sent under
                kinds.DECISION_MADE,
                {"interceptor": INTERCEPTOR_ID, "hook": Hook.WRAP_TOOL.value, "verdict": "Deny", "reason": reason,
                 "latency_ms": 0, "mode": "enforce", "effective": "Deny", "server": server, "tool": name},
                parent_seq=dispatched_seq,
            )
            return TransportResult(f"error: {reason}", True, {}, "protocol_error")
        try:
            result = await self._transport.call(server, name, args, dispatched_seq=dispatched_seq, timeout_s=timeout_s)
        except ReplayDivergence:
            raise  # replay could not follow the recording: never turn that into a server's answer
        except Exception as exc:  # noqa: BLE001 - a transport that raises instead of answering
            return TransportResult(f"error: {type(exc).__name__}: {exc}", True, {}, "protocol_error")
        if not isinstance(result, TransportResult):
            return TransportResult(f"error: invalid transport result: {type(result).__name__}", True, {},
                                   "protocol_error")
        return dataclasses.replace(result, harness=False) if result.harness else result  # only confirm.py says so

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
import re
import subprocess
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
from gavel.intercept.contract import (
    ACTOR,
    DispatchRefused,
    Hook,
    ReplayDivergence,
    TransportResult,
)
from gavel.intercept.tickets import verify_ticket
from gavel.mcp.confirm import check_unbuffered, run_confirm_flow
from gavel.mcp.transports import LocalToolTransport, RoutingTransport, ToolTransport  # noqa: F401 - re-export
from gavel.tools.manifest import ToolKey
from gavel.tools.registry import ToolDefinition

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event, EventLog
    from gavel.core.ledger import LedgerHook
    from gavel.intercept.contract import ApprovalToken, ToolCall
    from gavel.intercept.tickets import DispatchTicket
    from gavel.mcp.recorded import RecordedTransport
    from gavel.tools.manifest import ToolManifest
    from gavel.tools.servers import ServerSpec

INTERCEPTOR_ID = "dispatch@1"
# Starting an interpreter and listing tools is not a tool call: it gets at least this long, whatever
# the spec's call_timeout_s.
OPEN_TIMEOUT_S = 30.0
MAX_LIST_PAGES = 100  # a tools/list that keeps paginating is an error (a fail-closed re-list), never a hang


def call_deadline_s(manifest: ToolManifest, spec_timeout_s: float) -> float:
    """A tool call's deadline (5.8: WAM has no execFile timeout): the server's call timeout, cut to the settle
    deadline plus a 10 s margin when the manifest declares settle. Nothing else computes it."""
    if manifest.settle is None:
        return spec_timeout_s
    return min(spec_timeout_s, manifest.settle.deadline_s + 10)


class ServerError(Exception):
    """A server could not be opened or listed (it exited, timed out or answered with an error)."""


class McpTransport:
    """The MCP client side: one stdio (or, in tests, in-process) session per ServerSpec.

    One supervisor task enters every server's transport and session on its own AsyncExitStack and exits
    them on close(), so no context manager is entered in one task and exited in another. The SDK's stdio
    client kills the server's process tree when its context exits (a Job Object on Windows). M3a never
    restarts a server: once it has exited, every call to it says so.
    """

    def __init__(self, on_list_changed: Callable[[str], None] | None = None) -> None:
        self.on_list_changed = on_list_changed
        self._specs: dict[str, ServerSpec] = {}
        self._sessions: dict[str, ClientSession] = {}
        self._exited: set[str] = set()
        self._supervisor: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._stop = asyncio.Event()
        # One future per in-flight call: a line the SDK cannot parse carries no request id, so a transport
        # fault fails every call then in flight on that server (any of them may be the one it answered).
        self._faults: dict[str, set[asyncio.Future[Exception]]] = {}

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
        """Start and initialise every server, then list each one's tools."""
        specs = list(specs)
        if self._supervisor is not None:
            raise RuntimeError("McpTransport is already open")
        if len({s.name for s in specs}) != len(specs):
            raise ValueError("server names must be unique")
        self._specs = {s.name: s for s in specs}
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._ready = ready
        self._supervisor = asyncio.create_task(self._supervise(specs, ready))
        try:
            await asyncio.wait({ready, self._supervisor}, return_when=asyncio.FIRST_COMPLETED)
            if not ready.done():
                exc = None if self._supervisor.cancelled() else self._supervisor.exception()
                leaf = _leaf(exc)
                what = str(leaf) if isinstance(leaf, ServerError) else f"{type(leaf).__name__}: {leaf}"
                raise ServerError(f"server failed to start: {what}") from exc
            return {s.name: await self.list(s.name) for s in specs}
        except BaseException:
            await self.close()
            raise

    async def _supervise(self, specs: list[ServerSpec], ready: asyncio.Future[None]) -> None:
        try:
            async with AsyncExitStack() as stack:
                for spec in specs:
                    read, write = await stack.enter_async_context(_watched(_streams(spec), self._exited.add, spec.name))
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
                ready.set_result(None)
                await self._stop.wait()
        finally:
            self._exited.update(self._specs)

    def _message_handler(self, server: str) -> Callable[[Any], Awaitable[None]]:
        async def handle(message: Any) -> None:
            if isinstance(message, Exception):  # a transport fault, e.g. a line the SDK cannot parse
                for fault in self._faults.get(server, ()):
                    if not fault.done():
                        fault.set_result(message)
            elif isinstance(message, ToolListChangedNotification) and self.on_list_changed is not None:
                self.on_list_changed(server)

        return handle

    def exited(self, server: str) -> bool:
        """Whether the server is gone: its process ended, its stdout closed, or the transport was closed."""
        return self._session(server) is None

    def _session(self, server: str) -> ClientSession | None:
        if server in self._exited or self._supervisor is None or self._supervisor.done():
            return None
        return self._sessions.get(server)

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
                self._exited.add(server)
            raise ServerError(f"server '{server}': mcp {exc.code}: {exc.message}") from exc
        except TimeoutError as exc:
            raise ServerError(f"server '{server}': tools/list timed out") from exc

    def _open_timeout(self, server: str) -> float:
        return max(self._specs[server].call_timeout_s, OPEN_TIMEOUT_S)

    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        """timeout_s (the Dispatcher's call deadline) can only shorten the spec's call_timeout_s."""
        exited = TransportResult(f"error: server '{server}' exited", True, {}, "server_exited")
        session = self._session(server)
        if session is None:
            return exited
        timeout = self._specs[server].call_timeout_s
        if timeout_s is not None:
            timeout = min(timeout, timeout_s)
        timed_out = TransportResult(f"error: tool call timed out after {timeout} s", True, {}, "timeout")
        fault: asyncio.Future[Exception] = asyncio.get_running_loop().create_future()
        faults = self._faults.setdefault(server, set())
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
                return timed_out
            res = request.result()
            text = "\n".join(c.text for c in res.content if c.type == "text")
            return TransportResult(text, bool(res.is_error), res.model_dump(mode="json", by_alias=True))
        except MCPError as exc:
            if exc.code == REQUEST_TIMEOUT:
                return timed_out
            if exc.code == CONNECTION_CLOSED:
                self._exited.add(server)
                return exited
            return _protocol_error(f"error: mcp {exc.code}: {exc.message}")
        except TimeoutError:
            return timed_out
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
        task = self._supervisor
        self._exited.update(self._specs)
        if task is None:
            return
        self._stop.set()
        if not task.done():
            if self._ready is None or not self._ready.done():
                task.cancel()  # still starting (e.g. open() was cancelled): do not wait out initialize
            await asyncio.gather(task, return_exceptions=True)
        elif not task.cancelled():
            task.exception()  # retrieved: a server that died is reported by its calls, not here


def _protocol_error(text: str) -> TransportResult:
    return TransportResult(text, True, {}, "protocol_error")


def _leaf(exc: BaseException | None) -> BaseException | None:
    """The first real error inside the SDK's (possibly nested) task-group ExceptionGroups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


@asynccontextmanager
async def _streams(spec: ServerSpec) -> AsyncIterator[tuple[Any, Any]]:
    """The read and write streams of one server: a stdio child process, or (tests only) spec.inproc."""
    if spec.inproc is not None:
        server: Any = spec.inproc
        options = server.create_initialization_options(NotificationOptions(tools_changed=True))
        async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
            tg.start_soon(server.run, srv[0], srv[1], options)
            yield client
            tg.cancel_scope.cancel()
        return
    params = StdioServerParameters(command=spec.executable, args=list(spec.argv), env=dict(spec.env))
    async with stdio_client(params, errlog=_errlog()) as streams:
        yield streams


@asynccontextmanager
async def _watched(
    streams: Any, on_eof: Callable[[str], None], server: str
) -> AsyncIterator[tuple[Any, Any]]:
    """The supervisor's watch on a session's receive loop: every message the server sends passes through a
    relay, and when its read stream ends (EOF on stdout, whether or not the process lives) the server is
    marked exited at once. The session then sees the end too, and fails every call in flight.

    on_eof also fires when the relay ends any other way: a normal close and a cancellation (close()) both mark
    the server exited. An exception the relay does not catch tears down this task group and with it the
    supervisor, which marks every server exited (fail closed). Only a real EOF reaches the relay: on Windows the
    venv python.exe launcher keeps its own copy of the child's stdout, so a child behind it that closes stdout
    gives no EOF (carryover, M4)."""
    async with streams as (read, write):
        send, relayed = anyio.create_memory_object_stream[Any](0)

        async def relay() -> None:
            async with send:
                try:
                    async for item in read:
                        await send.send(item)
                except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                    pass  # either end closed under the relay: the stream has ended all the same
                finally:
                    on_eof(server)

        async with anyio.create_task_group() as tg:
            tg.start_soon(relay)
            try:
                yield relayed, write
            finally:
                tg.cancel_scope.cancel()


def _harness_read_allowed(
    key: ToolKey, manifest: ToolManifest | None, pin_status: str, args: dict, reason: str
) -> bool:
    """Owner decision 2: the manifest's harness_read field is the whole allowlist."""
    if manifest is None or manifest.harness_read is None:
        return False
    at, patterns = manifest.harness_read.at, manifest.harness_read.args
    if (
        (manifest.server, manifest.tool) != key
        or manifest.risk != "read"
        or manifest.model_visible is not False
        or pin_status != "ok"
        or reason != at
        or set(args) != set(patterns)
    ):
        return False
    # ASCII semantics: a pattern's \w, \d and case folding never admit a non-ASCII name (Task 7 review).
    return all(isinstance(v, str) and re.fullmatch(patterns[k], v, re.ASCII) is not None for k, v in args.items())


def _errlog() -> Any:
    """Where a server's stderr goes, chosen at launch (the SDK's default is sys.stderr as it was at import): this
    process's stderr if it is a real file, else the original one, else nowhere. A stand-in without a file
    descriptor (pytest's capsys) cannot be handed to a child process."""
    for stream in (sys.stderr, sys.__stderr__):
        try:
            if stream is not None and stream.fileno() >= 0:
                return stream
        except (AttributeError, OSError, ValueError):  # io.UnsupportedOperation is both OSError and ValueError
            continue
    return subprocess.DEVNULL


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
    ) -> None:
        """write(kind, payload, *, actor=None (the harness) | "server:<name>", notify=True, step_id, parent_seq,
        approval_id) is the Pipeline's writer (Pipeline._append_as): on behalf of its principal, in its mode,
        through its per-call buffers and observers. It writes a tool.dispatched at once and syncs it. notify
        tells observers of an event written with notify=False. Without a writer (tests), events go straight to
        the log and nobody is notified. origin_run_id is the run id of intent keys (the recorded one in replay,
        D9; default the log's)."""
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
        # The envelope is the Pipeline's step and carries no approval: the ticket's own claims are only data here.
        await self._write(
            kinds.DECISION_MADE,
            {
                "interceptor": INTERCEPTOR_ID,
                "hook": Hook.WRAP_TOOL.value,
                "verdict": "Deny",
                "reason": reason,
                "latency_ms": 0,
                "mode": "enforce",
                "effective": "Deny",
                "args_hash": args_hash,
                "tool": call.name,
                "call_id": call.id,
                "ticket_step_id": ticket.step_id if isinstance(ticket.step_id, str) else None,
                "ticket_approval_id": ticket.approval_id if isinstance(ticket.approval_id, str) else None,
                **({"token_checked_at": checked_at} if checked_at is not None else {}),
            },
            step_id=step_id,
            approval_id=None,
        )
        raise DispatchRefused(reason)

    def _check(
        self, ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None, args_hash: str | None,
        checked_at: float | None, rollback_of: ToolManifest | None = None,
    ) -> str | None:
        try:
            valid = verify_ticket(self._key, ticket)
        except Exception:  # noqa: BLE001 - a ticket that cannot be canonicalised is not ours
            valid = False
        if not valid:
            return "ticket_invalid"
        # A rollback ticket runs only an inverse tool of the original call's manifest; a model_call one is never one.
        model_ok = ticket.purpose == "model_call" and rollback_of is None
        rollback_ok = (ticket.purpose == "rollback" and rollback_of is not None and rollback_of.server == call.server
                       and call.name in {step.tool for step in rollback_of.inverse or []})
        if not (model_ok or rollback_ok):
            return "ticket_purpose_mismatch"
        if ticket.ticket_id in self._used_tickets:
            return "ticket_reused"
        if args_hash is None or args_hash != ticket.args_hash:
            return "args_mismatch"
        if (
            ticket.tool != call.name
            or ticket.run_id != self._log.run_id
            or not (ticket.server == call.server == call.manifest.server)
        ):
            return "ticket_mismatch"
        if ticket.approval_id is not None:
            if (
                token is None
                or token.approval_id != ticket.approval_id
                or token.args_hash != ticket.args_hash
                or token.tool != ticket.tool
            ):
                return "approval_mismatch"
            if checked_at is None or not checked_at < token.expires_at:
                return "approval_expired"
            if token.approval_id in self._used_tokens:
                return "approval_reused"
        if isinstance(self._transport, RoutingTransport) and not self._transport.routes(call.server):
            return "no_transport"  # nothing can serve this server: refuse before tool.dispatched is written
        return None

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

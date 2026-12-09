"""The only path to tool execution (design 4.10).

Nothing outside gavel/intercept/pipeline.py imports this module at runtime. The Dispatcher runs a tool
only for a ticket the Pipeline minted (HMAC under a key only the Pipeline holds), once, for exactly the
args hash the gate chain allowed, and with a live single-use approval token when one was required.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import Hook
from gavel.intercept.tickets import verify_ticket

if TYPE_CHECKING:
    from gavel.core.events import Event, EventLog
    from gavel.intercept.contract import ApprovalToken, ToolCall
    from gavel.intercept.tickets import DispatchTicket

INTERCEPTOR_ID = "dispatch@1"
ACTOR = "harness"


class DispatchRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ToolTransport(Protocol):
    async def call(self, server: str, name: str, args: dict) -> dict: ...


class LocalToolTransport:
    """M2 transport: in-process functions by tool name. M3 adds the MCP session beside it, here only."""

    def __init__(self, tools: Mapping[str, Callable[[dict], Any]]) -> None:
        self._tools = dict(tools)

    async def call(self, server: str, name: str, args: dict) -> dict:
        fn = self._tools.get(name)
        if fn is None:
            raise LookupError(f"unknown tool '{name}'")
        out = fn(args)
        if inspect.isawaitable(out):
            out = await out
        return out


class Dispatcher:
    def __init__(
        self,
        transport: ToolTransport,
        key: bytes,
        log: EventLog,
        clock: Callable[[], float],
        *,
        on_behalf_of: str = "",
        mode: str = "live",
        emit: Callable[[Event], Awaitable[None]] | None = None,
    ) -> None:
        self._transport = transport
        self._key = key
        self._log = log
        self._clock = clock
        self._on_behalf_of = on_behalf_of
        self._mode = mode
        self._emit = emit
        self._used_tickets: set[str] = set()
        self._used_tokens: set[str] = set()

    def __repr__(self) -> str:  # never reveal the key
        return "Dispatcher(<key>)"

    async def _append(self, kind: str, payload: dict[str, Any], ticket: DispatchTicket) -> None:
        event = self._log.append(
            kind,
            payload,
            actor=ACTOR,
            on_behalf_of=self._on_behalf_of,
            step_id=ticket.step_id if isinstance(ticket.step_id, str) else None,
            approval_id=ticket.approval_id if isinstance(ticket.approval_id, str) else None,
            mode=self._mode,
        )
        if self._emit is not None:
            await self._emit(event)

    async def _refuse(self, reason: str, ticket: DispatchTicket, args_hash: str | None, tool: str) -> None:
        await self._append(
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
                "tool": tool,
            },
            ticket,
        )
        raise DispatchRefused(reason)

    def _check(self, ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None, args_hash: str | None
               ) -> str | None:
        try:
            valid = verify_ticket(self._key, ticket)
        except Exception:  # noqa: BLE001 - a ticket that cannot be canonicalised is not ours
            valid = False
        if not valid:
            return "ticket_invalid"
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
            if not self._clock() < token.expires_at:
                return "approval_expired"
            if token.approval_id in self._used_tokens:
                return "approval_reused"
        return None

    async def call(self, ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None) -> dict:
        # Hash the exact object handed to the transport, so nothing can change between check and use.
        args = copy.deepcopy(call.args)
        try:
            args_hash: str | None = sha256_hex(args)
        except Exception:  # noqa: BLE001 - unhashable args never match a ticket
            args_hash = None
        reason = self._check(ticket, call, token, args_hash)
        if reason is not None:
            await self._refuse(reason, ticket, args_hash, call.name)
        self._used_tickets.add(ticket.ticket_id)
        if ticket.approval_id is not None:
            self._used_tokens.add(ticket.approval_id)
        await self._append(
            kinds.TOOL_DISPATCHED,
            {"args_hash": args_hash, "ticket_id": ticket.ticket_id, "tool": call.name},
            ticket,
        )
        # Durable before the call leaves the process: the record that it did, and the approval behind it (3.2).
        self._log.sync()
        return await self._transport.call(call.server, call.name, args)

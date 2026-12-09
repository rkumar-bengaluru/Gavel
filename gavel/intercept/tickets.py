"""Signed dispatch tickets: the Pipeline's proof that a call passed the gate chain (design 4.10)."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gavel.core.canon import canonical
from gavel.core.ulid import new_ulid

if TYPE_CHECKING:
    from gavel.intercept.contract import ApprovalToken, ToolCall


@dataclass(frozen=True, slots=True)
class DispatchTicket:
    ticket_id: str
    run_id: str
    step_id: str | None
    server: str
    tool: str
    args_hash: str
    approval_id: str | None
    mac: str


def ticket_mac(key: bytes, ticket: DispatchTicket) -> str:
    """HMAC-SHA256 (hex) over the JCS of every ticket field except mac."""
    fields = {k: v for k, v in dataclasses.asdict(ticket).items() if k != "mac"}
    return hmac.new(key, canonical(fields), hashlib.sha256).hexdigest()


def verify_ticket(key: bytes, ticket: DispatchTicket) -> bool:
    return hmac.compare_digest(ticket_mac(key, ticket), str(ticket.mac))


class TicketMint:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def __repr__(self) -> str:  # never reveal the key
        return "TicketMint(<key>)"

    def mint(
        self, call: ToolCall, token: ApprovalToken | None, run_id: str, step_id: str | None
    ) -> DispatchTicket:
        unsigned = DispatchTicket(
            ticket_id=new_ulid(),
            run_id=run_id,
            step_id=step_id,
            server=call.server,
            tool=call.name,
            args_hash=call.args_hash,
            approval_id=token.approval_id if token else None,
            mac="",
        )
        return dataclasses.replace(unsigned, mac=ticket_mac(self._key, unsigned))

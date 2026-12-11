"""Signed dispatch tickets: the Pipeline's proof that a call passed the gate chain (design 4.10)."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from gavel.core.canon import canonical, sha256_hex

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
    purpose: str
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
        self._minted: dict[tuple[str | None, str, str], int] = {}  # tickets minted per (step_id, call_id, purpose)

    def __repr__(self) -> str:  # never reveal the key
        return "TicketMint(<key>)"

    def mint(
        self,
        call: ToolCall,
        token: ApprovalToken | None,
        run_id: str,
        step_id: str | None,
        *,
        purpose: Literal["model_call", "rollback"] = "model_call",
    ) -> DispatchTicket:
        """The id is deterministic (D9): replay mints the same ids for the same (step, call, purpose) sequence."""
        slot = (step_id, call.id, purpose)
        n = self._minted.get(slot, 0)
        self._minted[slot] = n + 1
        unsigned = DispatchTicket(
            ticket_id="tk-" + sha256_hex([step_id, call.id, purpose, n])[:24],
            run_id=run_id,
            step_id=step_id,
            server=call.server,
            tool=call.name,
            args_hash=call.args_hash,
            approval_id=token.approval_id if token else None,
            purpose=purpose,
            mac="",
        )
        return dataclasses.replace(unsigned, mac=ticket_mac(self._key, unsigned))

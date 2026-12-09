"""Approval port: how an escalation reaches a human (design 4.7)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from gavel.intercept.contract import ApprovalCard


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    action: Literal["approve", "edit", "reject"]
    approver: str
    edited_args: dict | None = None


class ApprovalPort(Protocol):
    async def request(self, card: ApprovalCard) -> ApprovalDecision: ...

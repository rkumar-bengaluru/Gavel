"""The structured finding a Deny or Escalate from ArgValidate carries (design 7.6): field, reason, candidates.

Not `contract.Finding`, which is the 6.9 verification finding. It rides on `decision.made` (M6 D12)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ArgFinding:
    field: str | None  # the argument at fault, when one is
    reason: str  # what is wrong, as the model is told
    candidates: tuple[str, ...] = ()  # tools or values the model may pick instead

    def as_payload(self) -> dict:
        return {"field": self.field, "reason": self.reason, "candidates": list(self.candidates)}

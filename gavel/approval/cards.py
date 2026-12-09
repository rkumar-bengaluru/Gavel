"""Approval card construction (design 4.7)."""

from __future__ import annotations

import copy
from collections.abc import Sequence

from gavel.intercept.contract import APPROVAL_LABEL, ApprovalCard, Escalate, ToolCall


def build_card(call: ToolCall, escalations: Sequence[Escalate]) -> ApprovalCard:
    preview = next((e.card.preview for e in escalations if e.card is not None and e.card.preview), None)
    return ApprovalCard(
        tool=call.name,
        args=copy.deepcopy(call.args),
        args_hash=call.args_hash,
        reasons=tuple(e.reason for e in escalations),
        label=APPROVAL_LABEL,
        preview=copy.deepcopy(preview) if preview else None,
    )

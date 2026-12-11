"""Escalation to the human and the hash-bound approval token (design 4.7): a mixin of Pipeline."""

from __future__ import annotations

import copy
import dataclasses
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.approval.cards import build_card
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    Allow,
    ApprovalCard,
    ApprovalToken,
    Deny,
    Escalate,
    InterceptContext,
    ToolCall,
    Verdict,
    Warn,
)
from gavel.intercept.floor import floor_refusal
from gavel.intercept.wraps import POLICY_NEUTRAL

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable

    from gavel.approval.port import ApprovalPort
    from gavel.intercept.contract import Interceptor
    from gavel.intercept.gates import CallDecision
    from gavel.tools.registry import ToolRegistry


class ApprovalMixin:
    # Provided by Pipeline.
    interceptors: tuple[Interceptor, ...]
    log: Any
    registry: ToolRegistry
    approval_port: ApprovalPort | None
    clock: Callable[[], float]
    max_escalations: int
    escalations_requested: int
    _approval_lock: asyncio.Lock
    _new_approval_id: Callable[[], str]
    append: Callable[..., Awaitable[Any]]
    evaluate_tool_call: Callable[[ToolCall, InterceptContext], Awaitable[CallDecision]]
    _append_deny: Callable[..., Awaitable[Any]]

    async def resolve_escalation(
        self, call: ToolCall, escalations: Sequence[Escalate], ctx: InterceptContext
    ) -> tuple[Verdict, ApprovalToken | None, ToolCall]:
        """Ask the human; mint a hash-bound token on approve, re-run the full chain on edit (design 4.7)."""
        if self.approval_port is None:
            return Deny("no_approval_port"), None, call
        semantic = [e for e in escalations if e.reason.startswith("semantic_transform:")]
        if len(semantic) > 1:
            return Deny("multiple_semantic_transforms"), None, call
        sem_args: dict | None = None
        if semantic:
            sem_card = semantic[0].card
            sem_args = sem_card.preview.get("transformed_args") if sem_card and sem_card.preview else None
            if not isinstance(sem_args, dict):
                return Deny("invalid_semantic_transform"), None, call
        if self.escalations_requested >= self.max_escalations:
            await self._append_deny("escalation_budget@1", "escalation_budget", call.args_hash, ctx, call.name, call.id)
            return Deny("escalation_budget"), None, call
        self.escalations_requested += 1
        card = build_card(call, escalations)
        approval_id = self._new_approval_id()
        await self.append(
            kinds.APPROVAL_REQUESTED,
            {"approval_id": approval_id, "args_hash": call.args_hash, "tool": call.name},
            ctx=ctx,
            approval_id=approval_id,
            blobs={"card": self.log.blobs.put_json(dataclasses.asdict(card))},
        )
        start = time.perf_counter()
        try:
            async with self._approval_lock:  # one card at a time, even for concurrent read batches
                decision = await self.approval_port.request(card)
        except Exception as exc:  # noqa: BLE001 - fail closed
            await self.append(
                kinds.APPROVAL_RESOLVED,
                {
                    "approval_id": approval_id,
                    "action": "error",
                    "approver": "",
                    "latency_ms": int((time.perf_counter() - start) * 1000),
                    "error": type(exc).__name__,
                },
                ctx=ctx,
                approval_id=approval_id,
            )
            return Deny("host_error:approval_port"), None, call
        latency_ms = int((time.perf_counter() - start) * 1000)
        payload: dict[str, Any] = {
            "approval_id": approval_id,
            "action": decision.action,
            "approver": decision.approver,
            "latency_ms": latency_ms,
        }
        if decision.action not in ("approve", "edit", "reject"):
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
            return Deny("invalid_approval_decision"), None, call
        edited: dict | None = None
        if decision.action == "edit":
            edited = decision.edited_args
            payload["edited_args"] = copy.deepcopy(edited)  # a human decision is a recorded boundary (11.1)
        elif decision.action == "approve" and sem_args is not None:
            # Approving a semantic transform approves the transformed args, so the token binds their hash (4.4).
            edited = sem_args
        if decision.action == "reject":
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
            return Deny("rejected_by_human"), None, call
        if edited is not None:
            new_call = dataclasses.replace(call, args=copy.deepcopy(edited), args_hash=sha256_hex(edited))
            if (refusal := floor_refusal(new_call, self.registry)) is not None:
                # The floor would refuse this edit at dispatch: say so now instead of asking again.
                await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
                await self._append_deny("pipeline_floor@1", refusal[0], new_call.args_hash, ctx, call.name, call.id)
                return Deny(refusal[0], model_message=refusal[1]), None, call
            if decision.action == "approve":
                token = self._mint_token(new_call, card, decision.approver, approval_id, ctx)
                payload["token"] = dataclasses.asdict(token)
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
            dec = await self.evaluate_tool_call(new_call, ctx)
            if isinstance(dec.verdict, Escalate):
                return await self.resolve_escalation(dec.call, dec.escalations, ctx)
            if decision.action == "approve" and isinstance(dec.verdict, Allow | Warn):
                return dec.verdict, token, dec.call
            return dec.verdict, None, dec.call
        token = self._mint_token(call, card, decision.approver, approval_id, ctx)
        payload["token"] = dataclasses.asdict(token)
        await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
        return Allow(), token, call

    def _mint_token(
        self, call: ToolCall, card: ApprovalCard, approver: str, approval_id: str, ctx: InterceptContext
    ) -> ApprovalToken:
        return ApprovalToken(
            approval_id=approval_id,
            run_id=self.log.run_id,
            step_id=ctx.step_id,
            tool=call.name,
            args_hash=call.args_hash,
            manifest_hash=call.manifest.hash(),
            policy_hash=sha256_hex(
                sorted(f"{i.id}@{i.version}" for i in self.interceptors if i.id not in POLICY_NEUTRAL)
            ),
            preview_hash=sha256_hex(card.preview) if card.preview else "",
            approver=approver,
            expires_at=self.clock() + 300,
            single_use=True,
        )

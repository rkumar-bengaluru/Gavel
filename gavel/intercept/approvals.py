"""Escalation to the human and the hash-bound approval token (design 4.7): a mixin of Pipeline.

Pre-execution cards (resolve_escalation) carry the state-derived preview (D14); post-execution escalation cards
(escalate_after, D11) carry the finding. Both are recorded as approval.requested / approval.resolved.
"""

from __future__ import annotations

import copy
import dataclasses
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.approval.cards import build_card, build_escalation_card
from gavel.change.rows import compensate_text
from gavel.change.types import ProbeError, TemplateError
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    PICK_PREFIXES,
    Allow,
    ApprovalCard,
    ApprovalToken,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    ToolCall,
    ToolOutcome,
    Verdict,
    Warn,
)
from gavel.intercept.floor import floor_refusal
from gavel.intercept.wraps import POLICY_NEUTRAL

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable

    from gavel.approval.port import ApprovalDecision, ApprovalPort
    from gavel.change.types import Preview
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
    halted: str | None
    executor: Any
    _approval_lock: asyncio.Lock
    _new_approval_id: Callable[[], str]
    append: Callable[..., Awaitable[Any]]
    evaluate_tool_call: Callable[[ToolCall, InterceptContext], Awaitable[CallDecision]]
    _append_deny: Callable[..., Awaitable[Any]]

    async def resolve_escalation(
        self, call: ToolCall, escalations: Sequence[Escalate], ctx: InterceptContext
    ) -> tuple[Verdict, ApprovalToken | None, ToolCall]:
        """Ask the human; mint a hash-bound token on approve, re-run the full chain on edit (design 4.7)."""
        if self.approval_port is None:  # replay reads config.port.approval_port (M4a T12)
            await self._append_deny("no_approval_port@1", "no_approval_port", call.args_hash, ctx, call.name, call.id)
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
        # Second review C13: the preview comes before the approval id is drawn. A failed preview draws none: replay
        # serves the ids from the recorded approval.requested events, in order. A pick asks which target, not whether
        # to change it: no preview (D13, F2).
        picks = [e.reason.startswith(PICK_PREFIXES) for e in escalations]
        preview, failed = (None, None) if picks and all(picks) else await self._preview_for(call, sem_args, ctx)
        if failed is not None:
            return failed, None, call
        self.escalations_requested += 1
        card = build_card(call, escalations, preview=preview, agent_says=self._agent_says(),
                          used=self.escalations_requested, limit=self.max_escalations)
        approval_id = self._new_approval_id()
        await self.append(
            kinds.APPROVAL_REQUESTED,
            {"approval_id": approval_id, "args_hash": call.args_hash, "tool": call.name},
            ctx=ctx,
            approval_id=approval_id,
            blobs={"card": self.log.blobs.put_json(dataclasses.asdict(card))},
        )
        decision, payload = await self._ask_port(card, approval_id, ctx)
        if decision is None:
            return Deny("host_error:approval_port"), None, call
        if any(picks) and decision.action not in ("edit", "reject"):  # D13, F2: never approve the unrepaired args
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
            await self._append_deny("approval_pick@1", "invalid_pick_decision", call.args_hash, ctx, call.name, call.id)
            return Deny("invalid_pick_decision"), None, call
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
                token = self._mint_token(new_call, card, preview, decision.approver, approval_id, ctx)
                payload["token"] = dataclasses.asdict(token)
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
            dec = await self.evaluate_tool_call(new_call, ctx)
            if isinstance(dec.verdict, Escalate):
                approved = {r for r in card.reasons if not r.startswith("semantic_transform:")}
                same = dec.call.args_hash == new_call.args_hash
                if decision.action == "approve" and same and {e.reason for e in dec.escalations} <= approved:
                    # The re-chain asks only what the human just answered, about the same args: reuse the token,
                    # never ask twice. Args moved since are new to the human: asked again (4.10 test 3).
                    return Allow(), token, dec.call
                return await self.resolve_escalation(dec.call, dec.escalations, ctx)
            if decision.action == "approve" and isinstance(dec.verdict, Allow | Warn):
                return dec.verdict, token, dec.call
            return dec.verdict, None, dec.call
        token = self._mint_token(call, card, preview, decision.approver, approval_id, ctx)
        payload["token"] = dataclasses.asdict(token)
        await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
        return Allow(), token, call

    async def _preview_for(
        self, call: ToolCall, sem_args: dict | None, ctx: InterceptContext
    ) -> tuple[Preview | None, Deny | None]:
        """The state-derived preview of the call the human would approve (the transformed one for a semantic
        transform), which the executor caches for SnapshotWrap (D14). A failed read is a Deny, and no card."""
        if call.manifest.preview is None:
            return None, None
        shown = call
        if sem_args is not None:
            shown = dataclasses.replace(call, args=copy.deepcopy(sem_args), args_hash=sha256_hex(sem_args))
        try:
            return await self.executor.preview(shown, step_id=ctx.step_id), None
        except (ProbeError, TemplateError) as exc:
            reason = f"preview_failed:{type(exc).__name__}"
            text = exc.text if isinstance(exc, ProbeError) else str(exc)
            await self._append_deny("preview@1", reason, shown.args_hash, ctx, call.name, call.id)
            return None, Deny(reason, f"Could not read the current state of '{shown.args.get('name')}': {text}")

    def _agent_says(self) -> str | None:
        """The text of the last model.response that is the model's own words (no phase, a `single` call or a `reason`
        part, not a phase answer like "name: YES"): shown on the card as unverified, never as evidence (F30)."""
        last = next((e for e in reversed(self.log.events) if e.kind == kinds.MODEL_RESPONSE
                     and (e.payload.get("phase", "single") == "single" or e.payload.get("part") == "reason")), None)
        text = last.payload.get("text") if last is not None else None
        return text if isinstance(text, str) and text else None

    async def _ask_port(
        self, card: ApprovalCard, approval_id: str, ctx: InterceptContext
    ) -> tuple[ApprovalDecision | None, dict[str, Any]]:
        """Ask the port under the approval lock: (decision, the approval.resolved payload to write). A port error
        writes its own approval.resolved and gives (None, {}) (fail closed)."""
        assert self.approval_port is not None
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
            return None, {}
        return decision, {
            "approval_id": approval_id,
            "action": decision.action,
            "approver": decision.approver,
            "latency_ms": int((time.perf_counter() - start) * 1000),
        }

    async def escalate_after(self, call: ToolCall, outcome: ToolOutcome, ctx: InterceptContext) -> None:
        """The post-execution escalation card (design 9.6, D11): continue (approve) or halt (reject). A rejection,
        any other answer, a port error, no port or no budget left halts the run (fail closed); halt_escalate halts
        whatever the answer. It reads no clock: no token is minted, so the mint-clock stream stays aligned."""
        if self.halted is not None:
            return  # the run is already stopping: nothing more to ask
        halt = f"escalated:{call.name}:{outcome.status}"
        if self.approval_port is None or self.escalations_requested >= self.max_escalations:
            # Nobody can be asked: halt, recorded as the pre-execution path records it but under post_tool_call,
            # with a reason that is not a human's [h]alt.
            no_port = self.approval_port is None
            interceptor, reason = ("no_approval_port@1", "no_approval_port") if no_port else (
                "escalation_budget@1", "escalation_budget")
            await self._append_deny(interceptor, reason, call.args_hash, ctx, call.name, call.id,
                                    hook=Hook.POST_TOOL_CALL)
            self.halted = f"{halt}:{'no_port' if no_port else 'budget_exhausted'}"
            return
        self.escalations_requested += 1
        approval_id = self._new_approval_id()  # replay serves it from the recorded approval.requested
        ran = self.executor.dispatched_for(ctx.step_id, call.id)  # D14: compensate is filled from its snapshot
        held, snap = self.executor.held_snapshot(call)  # M2: an inherited or re-reconciled call's own snapshot first
        card = build_escalation_card(
            call, outcome, self.executor.ledger.report()["unknown"], self.escalations_requested,
            self.max_escalations, elapsed_s=self.executor.settle_elapsed(ctx.step_id, call.id),
            compensate=compensate_text(call, snap if held else ran.snapshot if ran is not None else None),
        )
        await self.append(
            kinds.APPROVAL_REQUESTED,
            {"approval_id": approval_id, "kind": "post_execution", "tool": call.name, "args_hash": call.args_hash,
             "response": outcome.response},
            ctx=ctx,
            approval_id=approval_id,
            blobs={"card": self.log.blobs.put_json(dataclasses.asdict(card))},
        )
        decision, payload = await self._ask_port(card, approval_id, ctx)
        if decision is not None:
            await self.append(kinds.APPROVAL_RESOLVED, payload, ctx=ctx, approval_id=approval_id)
        if decision is None or decision.action != "approve" or outcome.response == "halt_escalate":
            self.halted = halt

    def _mint_token(
        self, call: ToolCall, card: ApprovalCard, preview: Preview | None, approver: str, approval_id: str,
        ctx: InterceptContext,
    ) -> ApprovalToken:
        if preview is not None:
            preview_hash = preview.hash  # the state the human saw (D14)
        else:
            preview_hash = sha256_hex(card.preview) if card.preview else ""
        return ApprovalToken(
            approval_id=approval_id,
            run_id=self.log.run_id,
            step_id=ctx.step_id,
            tool=call.name,
            args_hash=call.args_hash,
            manifest_hash=call.manifest.hash(),
            policy_hash=sha256_hex([  # D4: the active interceptors, the rules and the lists
                sorted(f"{i.id}@{i.version}" for i in self.interceptors if i.id not in POLICY_NEUTRAL),
                self.registry.rules.hash(), self.registry.lists.hash(),
            ]),
            preview_hash=preview_hash,
            approver=approver,
            expires_at=self.clock() + 300,
            single_use=True,
        )

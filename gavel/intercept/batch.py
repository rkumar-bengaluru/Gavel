"""The batch barrier (design 4.8): decide every call, then dispatch, as a mixin of Pipeline.

The ticket key, the Dispatcher and run_wrap_tool stay in pipeline.py; this module reaches them only
through self.run_wrap_tool and self._ticket_mint.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.ports import ToolResult
from gavel.intercept.contract import (
    Allow,
    ApprovalToken,
    Deny,
    DispatchRefused,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Substitute,
    ToolCall,
    ToolOutcome,
    Verdict,
    Warn,
)
from gavel.tools.manifest import ToolManifest

if TYPE_CHECKING:
    from gavel.intercept.history import HistoryView
    from gavel.intercept.pipeline import CallDecision
    from gavel.intercept.tickets import DispatchTicket, TicketMint
    from gavel.models.base import ToolCallReq

ACTOR = "harness"

CANCELLED_TEXT = "cancelled: sibling rejected"
HALTED_TEXT = "cancelled: run halted"


def _unknown_manifest(name: str) -> ToolManifest:
    """A tool missing from the manifests is treated as destructive and hidden (fail closed, R4)."""
    return ToolManifest(tool=name, server="unknown", risk="destructive", model_visible=False, category="unknown")


def _stops_batch(decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool]) -> bool:
    """A Halt, or an escalation that did not end allowed, cancels every sibling (design 4.8, R26)."""
    verdict, _, _, escalated = decided
    return isinstance(verdict, Halt) or (escalated and not isinstance(verdict, Allow | Warn))


# A deeply nested result raises RecursionError from json.dumps: an error result, never a crash.
_SERIALISE_ERRORS = (TypeError, ValueError, RecursionError)


def _dumps(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False)


class BatchMixin:
    # Provided by Pipeline.
    log: Any
    principal: Any
    run_mode: str
    halted: str | None
    manifests: Mapping[str, ToolManifest]
    _history: HistoryView
    _ticket_mint: TicketMint
    append: Callable[..., Awaitable[Any]]
    evaluate_tool_call: Callable[[ToolCall, InterceptContext], Awaitable[CallDecision]]
    resolve_escalation: Callable[..., Awaitable[tuple[Verdict, ApprovalToken | None, ToolCall]]]
    run_wrap_tool: Callable[
        [InterceptContext, ToolCall, DispatchTicket, ApprovalToken | None], Awaitable[ToolOutcome]
    ]
    _result_actor: Callable[[int, ToolCall], str]

    # --- tool batches (design 4.8) ------------------------------------------------------

    def _manifest(self, name: str) -> ToolManifest:
        return self.manifests.get(name) or _unknown_manifest(name)

    def _ctx(self, hook: Hook, step_id: str | None, *, attrs: dict | None = None, **kw: Any) -> InterceptContext:
        return InterceptContext(
            hook=hook,
            run_id=self.log.run_id,
            step_id=step_id,
            seq=len(self.log.events),
            mode="live" if self.run_mode == "live" else "replay",
            principal=self.principal,
            actor=ACTOR,
            on_behalf_of=self.principal.user,
            history=self._history,
            attrs={"run_mode": self.run_mode, **(attrs or {})},
            **kw,
        )

    def _tool_ctx(self, step_id: str | None) -> InterceptContext:
        return self._ctx(Hook.PRE_TOOL_CALL, step_id)

    async def _decide(
        self, call: ToolCall, ctx: InterceptContext
    ) -> tuple[Verdict, ApprovalToken | None, ToolCall, bool]:
        """Final (verdict, token, call, escalated) for one call, approvals included."""
        dec = await self.evaluate_tool_call(call, ctx)
        if isinstance(dec.verdict, Escalate):
            return (*await self.resolve_escalation(dec.call, dec.escalations, ctx), True)
        return dec.verdict, None, dec.call, False

    async def _append_deny(
        self, interceptor: str, reason: str, args_hash: str | None, ctx: InterceptContext, tool: str | None
    ) -> None:
        """decision.made for a Deny the harness itself makes (not a configured interceptor)."""
        await self.append(
            kinds.DECISION_MADE,
            {
                "interceptor": interceptor,
                "hook": Hook.PRE_TOOL_CALL.value,
                "verdict": "Deny",
                "reason": reason,
                "latency_ms": 0,
                "mode": "enforce",
                "effective": "Deny",
                "args_hash": args_hash,
                "tool": tool,
            },
            ctx=ctx,
        )

    async def _execute(
        self, decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool], ctx: InterceptContext
    ) -> ToolResult:
        verdict, token, call, _ = decided

        def res(text: str, is_error: bool, actor: str = ACTOR) -> ToolResult:
            return ToolResult(call_id=call.id, name=call.name, text=text, is_error=is_error, actor=actor)

        if isinstance(verdict, Deny):
            return res(verdict.model_message, True)
        if isinstance(verdict, Halt):
            return res(f"halted: {verdict.reason}", True)
        if isinstance(verdict, Substitute):
            try:
                return res(_dumps(verdict.result), False)
            except _SERIALISE_ERRORS as exc:
                return res(f"error: result not serialisable: {type(exc).__name__}", True)
        if not isinstance(verdict, Allow | Warn):  # fail closed on anything else
            return res(f"error: not dispatched ({type(verdict).__name__})", True)
        ticket = self._ticket_mint.mint(call, token, self.log.run_id, ctx.step_id)
        start = len(self.log.events)
        try:
            outcome = await self.run_wrap_tool(ctx, call, ticket, token)
        except DispatchRefused as exc:
            return res(f"error: {exc.reason}", True)
        except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
            return res(f"error: {type(exc).__name__}: {exc}", True, self._result_actor(start, call))
        actor = self._result_actor(start, call)
        if outcome.status in ("error", "not_executed"):
            return res(f"error: {outcome.error or outcome.status}", True, actor)
        try:
            return res(_dumps(outcome.raw_result), False, actor)
        except _SERIALISE_ERRORS as exc:
            return res(f"error: result not serialisable: {type(exc).__name__}", True, actor)

    async def tool_batch(self, calls: Sequence[ToolCallReq], *, step_id: str | None) -> list[ToolResult]:
        """Evaluate and dispatch one model turn's calls under the approval barrier (design 4.8)."""
        if self.halted is not None:  # nothing dispatches once the run is halted
            return [ToolResult(call_id=r.id, name=r.name, text=HALTED_TEXT, is_error=True) for r in calls]
        ctx = self._tool_ctx(step_id)
        results: list[ToolResult | None] = [None] * len(calls)
        work: list[tuple[int, ToolCall]] = []
        dup_of: dict[int, int] = {}
        seen: dict[tuple[str, str, str], int] = {}
        for n, req in enumerate(calls):
            if req.parse_error is not None:
                await self._append_deny("parse@1", "parse_error", None, ctx, req.name)
                results[n] = ToolResult(
                    call_id=req.id,
                    name=req.name,
                    text=f"error: could not parse arguments: {req.parse_error}",
                    is_error=True,
                )
                continue
            try:
                call = ToolCall.from_req(req, self._manifest(req.name))
            except ValueError as exc:  # args that JCS cannot hash cannot be bound to a ticket
                await self._append_deny("parse@1", "unhashable_args", None, ctx, req.name)
                results[n] = ToolResult(
                    call_id=req.id, name=req.name, text=f"error: invalid arguments: {exc}", is_error=True
                )
                continue
            if not call.manifest.model_visible or call.manifest.server == "unknown":
                # Structural floor, independent of any gate: hidden or unknown tools never dispatch (4.10).
                await self._append_deny("pipeline_floor@1", "tool_not_available", call.args_hash, ctx, call.name)
                results[n] = ToolResult(
                    call_id=req.id, name=req.name, text=f"Tool '{req.name}' is not available.", is_error=True
                )
                continue
            key = (call.name, call.intent_key, call.args_hash)
            if key in seen:
                dup_of[n] = seen[key]
                continue
            seen[key] = n
            work.append((n, call))

        all_read = all(r is None for r in results) and all(c.manifest.risk == "read" for _, c in work)
        if all_read:
            decided = list(await asyncio.gather(*(self._decide(c, ctx) for _, c in work)))
        else:
            # Barrier: every chain (approvals included) is evaluated before anything is dispatched.
            decided = []
            for _, c in work:
                decided.append(await self._decide(c, ctx))
                if _stops_batch(decided[-1]):
                    break  # the rest are cancelled; never ask the human about them

        stoppers = [(n, d) for (n, _), d in zip(work, decided, strict=False) if _stops_batch(d)]
        if stoppers:
            halt = next((d[0] for _, d in stoppers if isinstance(d[0], Halt)), None)
            if halt is not None and self.halted is None:
                self.halted = halt.reason
            stopped = {n for n, _ in stoppers}
            for n, d in stoppers:
                results[n] = await self._execute(d, ctx)
            for n, req in enumerate(calls):
                if n in stopped or dup_of.get(n) in stopped or results[n] is not None:
                    continue  # stoppers, their duplicates and parse/floor errors keep their own result
                results[n] = ToolResult(call_id=req.id, name=req.name, text=CANCELLED_TEXT, is_error=True)
        elif all_read:
            done = await asyncio.gather(*(self._execute(d, ctx) for d in decided))
            for (n, _), r in zip(work, done, strict=True):
                results[n] = r
        else:
            for (n, _), d in zip(work, decided, strict=True):
                results[n] = await self._execute(d, ctx)

        for n, first in dup_of.items():
            if (src := results[first]) is not None:
                results[n] = src.model_copy(update={"call_id": calls[n].id})
        missing = [calls[n].id for n, r in enumerate(results) if r is None]
        if missing:
            raise RuntimeError(f"tool_batch produced no result for calls {missing}")
        return [r for r in results if r is not None]

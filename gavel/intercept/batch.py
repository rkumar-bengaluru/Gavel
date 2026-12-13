"""The batch barrier (design 4.8): decide every call, then dispatch, as a mixin of Pipeline.

The ticket key, the Dispatcher and run_wrap_tool stay in pipeline.py; this module reaches them only
through self.run_wrap_tool and self._ticket_mint.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.change.response import ESCALATING, plan_response
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ports import ToolResult
from gavel.intercept import eventbuf
from gavel.intercept.contract import (
    ACTOR,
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
    TransportResult,
    Verdict,
    Warn,
    result_text,
)
from gavel.intercept.floor import check_harness_read, floor_refusal
from gavel.intercept.wraps import WrapFailed
from gavel.tools.manifest import ToolManifest

if TYPE_CHECKING:
    from gavel.intercept.gates import CallDecision
    from gavel.intercept.history import HistoryView
    from gavel.intercept.tickets import DispatchTicket, TicketMint
    from gavel.intercept.tool_lists import ToolLists
    from gavel.models.base import ToolCallReq
    from gavel.tools.registry import ToolRegistry

CANCELLED_TEXT = "cancelled: sibling rejected"
HALTED_TEXT = "cancelled: run halted"
SIBLING_FAILED_TEXT = "cancelled: sibling dispatch failed"


def _unknown_manifest(name: str) -> ToolManifest:
    """A tool missing from the manifests is treated as destructive and hidden (fail closed, R4)."""
    return ToolManifest(tool=name, server="unknown", risk="destructive", model_visible=False, category="unknown")


def _stops_batch(decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool]) -> bool:
    """A Halt, or an escalation that did not end allowed, cancels every sibling (design 4.8, R26)."""
    verdict, _, _, escalated = decided
    return isinstance(verdict, Halt) or (escalated and not isinstance(verdict, Allow | Warn))


def _harness(call_id: str, name: str, text: str) -> ToolResult:
    """An error result the harness made for the model call (no server answered it)."""
    return ToolResult(call_id=call_id, name=name, text=text, is_error=True, origin="harness")


def _from_outcome(
    call: ToolCall, outcome: ToolOutcome, produced: tuple[int, TransportResult] | None, approval_id: str | None
) -> ToolResult:
    """origin is "dispatched" only for the very outcome the innermost layer produced: its dispatched_seq and
    the same TransportResult object, unaltered. Any other wrap outcome is "substituted" (rulings C8, R11).
    dispatched_seq is kept only when it is the seq the innermost layer wrote, so a wrap cannot forge one."""
    seq_ok = produced is not None and outcome.dispatched_seq == produced[0]
    tr = outcome.transport
    # not_executed over the innermost's own result (SettleVerifyWrap: WAM cancelled or expired the request) is an
    # annotation: the model sees what the server (or the confirm flow) answered, under its own origin.
    kept = seq_ok and produced is not None and tr is produced[1]
    failed = outcome.status == "error" or (outcome.status == "not_executed" and not kept)
    dispatched = kept and not failed
    if failed:
        text, is_error = f"error: {outcome.error or outcome.status}", True
    else:  # a wrap may still answer with a bare raw_result
        shown = tr if tr is not None else result_text(outcome.raw_result)
        text, is_error = shown.text, shown.is_error or outcome.status == "not_executed"
    shown_outcome = tr.outcome if tr is not None else None
    inner = produced[1] if produced is not None else None
    # What the server answered, kept only when the model was shown something else (a wrap or a failure).
    differs = inner is not None and (text, is_error, shown_outcome) != (inner.text, inner.is_error, inner.outcome)
    return ToolResult(
        call_id=call.id,
        name=call.name,
        text=text,
        is_error=is_error,
        # A harness-made result of a dispatched call (tr.harness) keeps its seq but names no server.
        origin=("harness" if tr.harness else "dispatched") if dispatched and tr is not None else "substituted",
        server=call.server if dispatched and tr is not None and not tr.harness else None,
        dispatched_seq=outcome.dispatched_seq if seq_ok else None,
        approval_id=approval_id,  # the call ran under the token (dispatched or substituted)
        transport_outcome=shown_outcome,
        transport={"text": inner.text, "is_error": inner.is_error, "outcome": inner.outcome} if differs else None,
    )


class BatchMixin:
    # Provided by Pipeline.
    log: Any
    principal: Any
    run_mode: str
    halted: str | None
    registry: ToolRegistry
    tool_lists: ToolLists
    _event_mode: str
    _history: HistoryView
    _ticket_mint: TicketMint
    _produced: dict[tuple[str | None, str], tuple[int, TransportResult]]
    executor: Any
    append: Callable[..., Awaitable[Any]]
    flush: Callable[[Sequence[eventbuf.CallBuffer]], Awaitable[None]]
    evaluate_tool_call: Callable[[ToolCall, InterceptContext], Awaitable[CallDecision]]
    resolve_escalation: Callable[..., Awaitable[tuple[Verdict, ApprovalToken | None, ToolCall]]]
    escalate_after: Callable[[ToolCall, ToolOutcome, InterceptContext], Awaitable[None]]
    run_wrap_tool: Callable[
        [InterceptContext, ToolCall, DispatchTicket, ApprovalToken | None], Awaitable[ToolOutcome]
    ]

    # --- tool batches (design 4.8) ------------------------------------------------------

    async def _apply_list_changes(self, step_id: str | None) -> None:
        """Re-list the servers that announced list_changed (replay: apply the recorded re-lists of this step)
        and log one tools.listed each. A changed tool's pin is no longer ok: it leaves visible(), and ToolPin
        denies its calls tool_definition_changed. A change that moves another server's clashes re-logs it (C18)."""
        await self.tool_lists.apply(self.registry, self.append, self.log.blobs, step_id, replay=self.run_mode == "replay")

    def _manifest(self, name: str) -> ToolManifest:
        resolved = self.registry.resolve(name)
        return resolved[1] if resolved is not None else _unknown_manifest(name)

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

    async def _logged_harness_read(
        self, key: tuple[str, str], args: object, reason: str, send: Callable[[], Awaitable[TransportResult]]
    ) -> TransportResult:
        """Every harness read (M4a Task 6b): the floor's host check (Locks 2 and 5), then send(), the Dispatcher
        (Lock 3 and owner decision 2). A refusal by either is logged as decision.made before it raises: never
        silent. Its hook is agent_startup or agent_shutdown for those reads, gavel.wrap_tool for a probe read."""
        interceptor = "pipeline_floor@1"
        try:
            check_harness_read(self.registry, key, args)
            interceptor = "dispatch@1"
            return await send()
        except DispatchRefused as exc:
            hook = {"startup": Hook.AGENT_STARTUP, "shutdown": Hook.AGENT_SHUTDOWN}.get(reason, Hook.WRAP_TOOL)
            try:
                args_hash: str | None = sha256_hex({} if args is None else args)
            except Exception:  # noqa: BLE001 - unhashable args are logged without a hash
                args_hash = None
            await self._append_deny(interceptor, exc.reason, args_hash, self._ctx(hook, None), key[1], None, hook)
            raise

    async def _append_deny(
        self, interceptor: str, reason: str, args_hash: str | None, ctx: InterceptContext, tool: str | None,
        call_id: str | None, hook: Hook = Hook.PRE_TOOL_CALL,
    ) -> None:
        """decision.made for a Deny the harness itself makes (not a configured interceptor); a post-execution one
        (escalate_after) is logged under post_tool_call."""
        await self.append(
            kinds.DECISION_MADE,
            {
                "interceptor": interceptor,
                "hook": hook.value,
                "verdict": "Deny",
                "reason": reason,
                "latency_ms": 0,
                "mode": "enforce",
                "effective": "Deny",
                "args_hash": args_hash,
                "tool": tool,
                "call_id": call_id,
            },
            ctx=ctx,
        )

    async def _execute(
        self, decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool], ctx: InterceptContext
    ) -> ToolResult:
        return (await self._execute_flagged(decided, ctx))[0]

    async def _execute_flagged(
        self, decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool], ctx: InterceptContext
    ) -> tuple[ToolResult, bool]:
        """(result, dispatch_failed): the flag is set when the dispatcher refused or an enforce wrap failed."""
        verdict, token, call, _ = decided
        if isinstance(verdict, Deny):
            return _harness(call.id, call.name, verdict.model_message), False
        if isinstance(verdict, Halt):
            return _harness(call.id, call.name, f"halted: {verdict.reason}"), False
        if isinstance(verdict, Substitute):  # a gate's answer: the harness made it
            tr = result_text(verdict.result)
            return ToolResult(call_id=call.id, name=call.name, text=tr.text, is_error=tr.is_error, origin="harness"), False
        if not isinstance(verdict, Allow | Warn):  # fail closed on anything else
            return _harness(call.id, call.name, f"error: not dispatched ({type(verdict).__name__})"), False
        ticket = self._ticket_mint.mint(call, token, self.log.run_id, ctx.step_id)
        approval_id = token.approval_id if token is not None else None
        try:
            outcome = await self.run_wrap_tool(ctx, call, ticket, token)
        except Exception as exc:  # noqa: BLE001 - any failure goes back to the model
            refused = isinstance(exc, DispatchRefused | WrapFailed)
            reason = exc.reason if refused else f"{type(exc).__name__}: {exc}"  # type: ignore[union-attr]
            produced = self._produced.pop((ctx.step_id, call.id), None)
            if produced is None and (key := self.executor.sent_intent(ctx.step_id, call.id)) is not None:
                seq = next((e.seq for e in reversed(self.log.events) if e.kind == kinds.TOOL_DISPATCHED
                            and e.payload.get("intent_key") == key and e.payload.get("purpose") == "model_call"), None)
                produced = (seq, None)  # the inner layer raised after the send began: it may have run
            if produced is not None:  # the call ran: never report it as not sent
                return await self._ran_unknown(call, reason, produced, approval_id, ctx), True
            return _harness(call.id, call.name, f"error: {reason}"), refused
        finally:
            produced = self._produced.pop((ctx.step_id, call.id), None)
        result = _from_outcome(call, outcome, produced, approval_id)
        # RollbackWrap plans the 6.7 response (SettleVerifyWrap the no-settle one); the batch only hands it off.
        verification = outcome.finding.outcome if outcome.finding is not None else None
        return await self._hand_off(call, outcome, result, verification, ctx), False

    async def _hand_off(
        self, call: ToolCall, outcome: ToolOutcome, result: ToolResult, verification: str | None,
        ctx: InterceptContext,
    ) -> ToolResult:
        """The one escalation path (design 6.7): the planned response goes on the result, and an escalating one
        goes to the human on a post-execution card (escalate_after, D11), which halts the run unless continued.
        escalated: halts are set only there."""
        if outcome.response in ESCALATING:
            await self.escalate_after(call, outcome, ctx)
        return result.model_copy(update={"verification": verification, "response": outcome.response})

    async def _ran_unknown(
        self, call: ToolCall, reason: str, produced: tuple[int | None, TransportResult | None], approval_id: str | None,
        ctx: InterceptContext,
    ) -> ToolResult:
        """An enforce wrap (or the inner layer, or verify) failed after the call was sent: its outcome is unknown.
        The ledger entry becomes unknown (never verified), and the 6.7 response for unknown goes through the same
        hand-off as a finding's (B10): a destructive or irreversible call escalates."""
        seq, tr = produced
        await self.executor.abandon(ctx.step_id, call.id)
        m = call.manifest
        # A read gets no receipt, so it claims no 6.7 response; what the server answered is kept when known.
        response = None if m.risk == "read" else plan_response(m.risk, m.reversibility, "unknown", "exact")
        result = ToolResult(
            call_id=call.id, name=call.name, text=f"error: {reason} (the call was dispatched; its outcome is unknown)",
            is_error=True, origin="harness", dispatched_seq=seq, approval_id=approval_id,
            transport_outcome=tr.outcome if tr is not None else None,
            transport={"text": tr.text, "is_error": tr.is_error, "outcome": tr.outcome} if tr is not None else None,
        )
        outcome = ToolOutcome(status="unknown", error=reason, response=response)
        return await self._hand_off(call, outcome, result, None if m.risk == "read" else "unknown", ctx)

    async def tool_batch(self, calls: Sequence[ToolCallReq], *, step_id: str | None) -> list[ToolResult]:
        """Evaluate and dispatch one model turn's calls under the approval barrier (design 4.8)."""
        if self.halted is not None:  # nothing dispatches once the run is halted
            return [_harness(r.id, r.name, HALTED_TEXT) for r in calls]
        await self._apply_list_changes(step_id)  # before any gate of this batch runs
        ctx = self._tool_ctx(step_id)
        results: list[ToolResult | None] = [None] * len(calls)
        work: list[tuple[int, ToolCall]] = []
        dup_of: dict[int, int] = {}
        seen: dict[tuple[str, str, str], int] = {}
        for n, req in enumerate(calls):
            if req.parse_error is not None:
                await self._append_deny("parse@1", "parse_error", None, ctx, req.name, req.id)
                results[n] = _harness(req.id, req.name, f"error: could not parse arguments: {req.parse_error}")
                continue
            try:
                call = ToolCall.from_req(req, self._manifest(req.name))
            except ValueError as exc:  # args that JCS cannot hash cannot be bound to a ticket
                await self._append_deny("parse@1", "unhashable_args", None, ctx, req.name, req.id)
                results[n] = _harness(req.id, req.name, f"error: invalid arguments: {exc}")
                continue
            if (refusal := floor_refusal(call, self.registry)) is not None:
                # Structural floor, independent of any gate and of every mode (4.10, floor.py).
                await self._append_deny("pipeline_floor@1", refusal[0], call.args_hash, ctx, call.name, call.id)
                results[n] = _harness(req.id, req.name, refusal[1])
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

        # Dedupe on the post-transform args: an allowed call equal to an earlier allowed one is not dispatched.
        post_seen: dict[tuple[str, str], int] = {}
        keep: list[int] = []
        for k, ((n, _), d) in enumerate(zip(work, decided, strict=False)):
            if isinstance(d[0], Allow | Warn):
                post_key = (d[2].name, d[2].args_hash)
                if post_key in post_seen:
                    dup_of[n] = post_seen[post_key]
                    continue
                post_seen[post_key] = n
            keep.append(k)
        for n, src in list(dup_of.items()):  # a duplicate of a duplicate points at the call that really runs
            while src in dup_of:
                src = dup_of[src]
            dup_of[n] = src
        work_all = work
        work = [work_all[k] for k in keep]
        decided = [decided[k] for k in keep]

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
                results[n] = _harness(req.id, req.name, CANCELLED_TEXT)
        elif all_read:
            # Concurrent: each call's events after its own tool.dispatched are queued in its buffer and written
            # here in model order, so the log does not depend on which server answered first (decision 3).
            bufs = [eventbuf.CallBuffer() for _ in decided]
            try:
                done = await asyncio.gather(
                    *(eventbuf.run_buffered(self._execute(d, ctx), b) for d, b in zip(decided, bufs, strict=True)),
                    return_exceptions=True,
                )
            finally:
                await self.flush(bufs)  # even when a call raised: what each call wrote is never lost
            for (n, _), r in zip(work, done, strict=True):
                if isinstance(r, BaseException):
                    raise r
                results[n] = r[0]
        else:
            failed = False
            for (n, _), d in zip(work, decided, strict=True):
                if failed or self.halted is not None:  # a failed dispatch or an escalation cancels later siblings
                    text = SIBLING_FAILED_TEXT if failed else HALTED_TEXT
                    results[n] = _harness(calls[n].id, calls[n].name, text)
                    continue
                results[n], failed = await self._execute_flagged(d, ctx)

        for n, first in dup_of.items():
            if (src := results[first]) is None:  # fail closed: a source without a result never crashes the batch
                results[n] = _harness(calls[n].id, calls[n].name, "error: duplicate of a call that produced no result")
            else:
                text = f"duplicate of call {src.call_id}; not executed again. Result of that call: {src.text}"
                # A duplicate ran nothing: it never carries the source's verification or response (6.7, 6.9).
                results[n] = src.model_copy(update={"call_id": calls[n].id, "text": text, "verification": None,
                                                    "response": None})
        missing = [calls[n].id for n, r in enumerate(results) if r is None]
        if missing:
            raise RuntimeError(f"tool_batch produced no result for calls {missing}")
        return [r for r in results if r is not None]

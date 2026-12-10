"""Gate chain, wrap_tool nesting and the batch barrier (design 4.4, 4.5, 4.8, 4.9, 4.10)."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import secrets
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import jsonpatch

from gavel.approval.cards import build_card
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ports import ToolResult
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.replay import ReplayWrap
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    DEFAULT_TIMEOUT_S,
    SEVERITY,
    Allow,
    ApprovalCard,
    ApprovalToken,
    Deny,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Interceptor,
    Kind,
    Substitute,
    ToolCall,
    ToolOutcome,
    Transform,
    Verdict,
    Warn,
    merge,
)
from gavel.intercept.history import HistoryView
from gavel.intercept.model_path import ModelPathMixin
from gavel.intercept.tickets import DispatchTicket, TicketMint
from gavel.mcp.dispatch import Dispatcher, DispatchRefused, LocalToolTransport, ToolTransport
from gavel.tools.manifest import ToolManifest

if TYPE_CHECKING:
    from gavel.approval.port import ApprovalPort
    from gavel.core.events import Event, EventLog
    from gavel.intercept.contract import Principal
    from gavel.models.base import ModelAdapter, ToolCallReq, ToolSpec

ACTOR = "harness"


@dataclass(frozen=True, slots=True)
class GateResult:
    verdict: Verdict
    escalations: tuple[Escalate, ...] = ()
    source: str = ""  # "<id>@<version>" of the interceptor that produced a stopping Transform


@dataclass(frozen=True, slots=True)
class CallDecision:
    verdict: Verdict
    call: ToolCall
    escalations: tuple[Escalate, ...]
    restarts: int


MAX_TRANSFORM_RESTARTS = 3
CANCELLED_TEXT = "cancelled: sibling rejected"
HALTED_TEXT = "cancelled: run halted"
# Infrastructure wraps that change no allow/deny outcome; they are left out of the token policy_hash so a
# replay (ReplayWrap) or a cached run (ModelCacheWrap) binds approvals to the same policy as the live run.
POLICY_NEUTRAL = frozenset({"replay", "model_cache"})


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


def _apply_patch(args: dict, patch: list[dict]) -> dict | None:
    """Apply an RFC 6902 patch to a copy of args; None if it does not apply."""
    try:
        out = jsonpatch.apply_patch(copy.deepcopy(args), patch)
    except Exception:  # noqa: BLE001 - any patch failure is a host error
        return None
    return out if isinstance(out, dict) else None


def _outer_cancelled() -> bool:
    """True if the current task is being cancelled from outside (not raised by the callee)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _timeout(i: Any) -> float:
    return getattr(i, "timeout_s", DEFAULT_TIMEOUT_S)


class Pipeline(ModelPathMixin):
    def __init__(
        self,
        interceptors: Sequence[Interceptor],
        log: EventLog,
        principal: Principal,
        approval_port: ApprovalPort | None,
        run_mode: Literal["live", "replay", "bench"] = "live",
        *,
        clock: Callable[[], float] = time.time,
        max_escalations: int = 5,
        tools: Mapping[str, Callable[[dict], Any]] | None = None,
        transport: ToolTransport | None = None,
        manifests: Mapping[str, ToolManifest] | None = None,
        specs: Sequence[ToolSpec] = (),
        adapter: ModelAdapter | None = None,
        id_source: Callable[[], str] = new_ulid,
    ) -> None:
        self.interceptors = tuple(interceptors)
        self.log = log
        self.principal = principal
        self.approval_port = approval_port
        self.run_mode = run_mode
        # The envelope allows live|replay|shadow: a bench run is recorded as live.
        self._event_mode = "live" if run_mode == "bench" else run_mode
        self.clock = clock
        self.max_escalations = max_escalations
        self.escalations_requested = 0
        # Kept by reference: ManifestGate and the manifests attached to calls must be the same object.
        self.manifests: Mapping[str, ToolManifest] = manifests if manifests is not None else {}
        self._specs = tuple(specs)
        self.adapter = adapter
        self._new_approval_id = id_source  # replay serves the recorded approval ids
        self._history = HistoryView(log, log.blobs)
        self.halted: str | None = None
        self._approval_lock = asyncio.Lock()
        # The ticket key and the dispatcher are private: only this Pipeline can mint a valid ticket (4.10).
        self._key = secrets.token_bytes(32)
        self._ticket_mint = TicketMint(self._key)
        self._dispatcher = Dispatcher(
            transport if transport is not None else LocalToolTransport(tools or {}),
            self._key,
            log,
            clock,
            on_behalf_of=principal.user,
            mode=self._event_mode,
            emit=self.emit,
        )
        for i in self.interceptors:
            if isinstance(i, ReplayWrap):
                i.bind_rerecord(self.append)

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return self._specs

    # --- event append and observer notification -------------------------------------

    @property
    def observers(self) -> list[Interceptor]:
        return [i for i in self.interceptors if i.kind == Kind.OBSERVER and i.mode != "off"]

    async def append(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        ctx: InterceptContext | None = None,
        **kw: Any,
    ) -> Event:
        """Append to the log, then notify observers."""
        if ctx is not None:
            kw.setdefault("step_id", ctx.step_id)
        kw.setdefault("actor", ACTOR)
        kw.setdefault("on_behalf_of", self.principal.user)
        kw.setdefault("mode", self._event_mode)
        event = self.log.append(kind, payload, **kw)
        await self.emit(event)
        return event

    async def emit(self, event: Event) -> None:
        obs = self.observers
        if not obs:
            return

        async def one(o: Interceptor) -> None:
            try:
                await asyncio.wait_for(o.on_event(event), _timeout(o))  # type: ignore[attr-defined]
            except (Exception, asyncio.CancelledError) as exc:
                if isinstance(exc, asyncio.CancelledError) and _outer_cancelled():
                    raise
                self.log.append(
                    kinds.OBSERVER_FAILED,
                    {"interceptor": f"{o.id}@{o.version}", "error": f"{type(exc).__name__}: {exc}"},
                    actor=ACTOR,
                    on_behalf_of=self.principal.user,
                    mode=self._event_mode,
                )

        await asyncio.gather(*(one(o) for o in obs))

    # --- gate chain -----------------------------------------------------------------

    def _chain(self, hook: Hook) -> list[Interceptor]:
        picked = [
            (i.priority, n, i)
            for n, i in enumerate(self.interceptors)
            if i.kind in (Kind.GATE, Kind.TRANSFORM) and hook in i.hooks and i.mode != "off"
        ]
        picked.sort(key=lambda t: (t[0], t[1]), reverse=hook.value.startswith("post_"))
        return [i for _, _, i in picked]

    async def run_gates(self, hook: Hook, ctx: InterceptContext) -> GateResult:
        if ctx.hook != hook:
            ctx = dataclasses.replace(ctx, hook=hook)
        effective: list[Verdict] = []
        escalations: list[Escalate] = []
        for i in self._chain(hook):
            verdict, latency_ms, tb = await self._evaluate(i, ctx)
            applied: Verdict | None = Allow() if (i.mode == "shadow" and verdict is not None) else verdict
            applied = self._resolve_transform(i, applied, ctx)
            blobs = {"traceback": self.log.blobs.put(tb.encode("utf-8"))} if tb else None
            await self.append(
                kinds.DECISION_MADE,
                {
                    "interceptor": f"{i.id}@{i.version}",
                    "hook": hook.value,
                    "verdict": "Abstain" if verdict is None else type(verdict).__name__,
                    "reason": getattr(verdict, "reason", "") or "",
                    "latency_ms": latency_ms,
                    "mode": i.mode,
                    "effective": "Abstain" if applied is None else type(applied).__name__,
                    "args_hash": ctx.tool.args_hash if ctx.tool else None,
                    "tool": ctx.tool.name if ctx.tool else None,
                },
                ctx=ctx,
                blobs=blobs,
            )
            if applied is None:
                continue
            if isinstance(applied, (Halt, Deny)):
                return GateResult(applied, tuple(escalations))
            if isinstance(applied, Transform):
                return GateResult(applied, tuple(escalations), f"{i.id}@{i.version}")
            if isinstance(applied, Escalate):
                escalations.append(applied)
            effective.append(applied)
        return GateResult(merge(effective), tuple(escalations))

    def _resolve_transform(self, i: Interceptor, applied: Verdict | None, ctx: InterceptContext) -> Verdict | None:
        """Decide what a Transform actually becomes, so decision.made logs the applied verdict."""
        if not isinstance(applied, Transform):
            return applied
        if applied.target == "result" and ctx.hook == Hook.PRE_TOOL_CALL:
            return None  # result transforms belong to post_tool_call
        if ctx.tool is None or not applied.semantic or ctx.tool.manifest.risk == "read":
            return applied
        new_args = _apply_patch(ctx.tool.args, applied.patch)
        if new_args is None:
            return Deny("host_error:transform_patch")
        return Escalate(
            f"semantic_transform:{i.id}",
            ApprovalCard(
                tool=ctx.tool.name,
                args=copy.deepcopy(ctx.tool.args),
                args_hash=ctx.tool.args_hash,
                reasons=(applied.reason,),
                label=APPROVAL_LABEL,
                preview={"transformed_args": new_args},
            ),
        )

    async def evaluate_tool_call(self, call: ToolCall, ctx: InterceptContext) -> CallDecision:
        """Run pre_tool_call, applying transforms and restarting the chain (design 4.4)."""
        restarts = 0
        while True:
            res = await self.run_gates(Hook.PRE_TOOL_CALL, dataclasses.replace(ctx, tool=call))
            if not isinstance(res.verdict, Transform):
                return CallDecision(res.verdict, call, res.escalations, restarts)
            if restarts >= MAX_TRANSFORM_RESTARTS:
                return CallDecision(Deny("transform_loop"), call, res.escalations, restarts)
            new_args = _apply_patch(call.args, res.verdict.patch)
            if new_args is None:
                return CallDecision(Deny("host_error:transform_patch"), call, res.escalations, restarts)
            await self.append(
                kinds.ARGS_TRANSFORMED,
                {
                    "before": call.args,
                    "after": new_args,
                    "interceptor": res.source,
                    "reason": res.verdict.reason,
                    "semantic": res.verdict.semantic,
                },
                ctx=ctx,
            )
            call = dataclasses.replace(call, args=new_args, args_hash=sha256_hex(new_args))
            restarts += 1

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
            await self._append_deny("escalation_budget@1", "escalation_budget", call.args_hash, ctx, call.name)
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
            manifest_hash=sha256_hex(dataclasses.asdict(call.manifest)),
            policy_hash=sha256_hex(
                sorted(f"{i.id}@{i.version}" for i in self.interceptors if i.id not in POLICY_NEUTRAL)
            ),
            preview_hash=sha256_hex(card.preview) if card.preview else "",
            approver=approver,
            expires_at=self.clock() + 300,
            single_use=True,
        )

    async def _evaluate(self, i: Interceptor, ctx: InterceptContext) -> tuple[Verdict | None, int, str | None]:
        timeout = _timeout(i)
        start = time.perf_counter()
        tb: str | None = None
        host_error = False
        try:
            verdict = await asyncio.wait_for(i.evaluate(ctx), timeout)  # type: ignore[attr-defined]
        except TimeoutError as exc:
            if time.perf_counter() - start >= timeout - 0.01:
                verdict = Deny("host_error:timeout")
            else:  # the gate raised its own TimeoutError
                verdict = Deny(f"host_error:{type(exc).__name__}")
                tb = traceback.format_exc()
            host_error = True
        except asyncio.CancelledError:
            if _outer_cancelled():
                raise
            verdict = Deny("host_error:CancelledError")
            tb = traceback.format_exc()
            host_error = True
        except Exception as exc:  # noqa: BLE001 - fail closed
            verdict = Deny(f"host_error:{type(exc).__name__}")
            tb = traceback.format_exc()
            host_error = True
        elapsed = time.perf_counter() - start
        if not host_error:
            if verdict is not None and type(verdict) not in SEVERITY:
                verdict = Deny("host_error:invalid_verdict")
            elif elapsed >= timeout:  # overran: a late verdict is never honoured
                verdict = Deny("host_error:timeout")
        return verdict, int(elapsed * 1000), tb

    # --- wrap_tool nesting and dispatch -------------------------------------------------

    def _wraps(self, hook: Hook = Hook.WRAP_TOOL) -> list[Interceptor]:
        picked = [
            (i.priority, n, i)
            for n, i in enumerate(self.interceptors)
            if i.kind == Kind.WRAP and hook in i.hooks and i.mode != "off"
        ]
        picked.sort(key=lambda t: (t[0], t[1]))
        return [i for _, _, i in picked]

    async def run_wrap_tool(
        self, ctx: InterceptContext, call: ToolCall, ticket: DispatchTicket, token: ApprovalToken | None
    ) -> ToolOutcome:
        """Nest the wraps (lower priority is outermost); the innermost call_next is the Dispatcher.

        Raises DispatchRefused if the Dispatcher refuses the ticket.
        """
        wraps = self._wraps()

        def layer(idx: int) -> Callable[[InterceptContext], Awaitable[ToolOutcome]]:
            async def call_next(c: InterceptContext) -> ToolOutcome:
                if idx == len(wraps):
                    # The dispatcher re-hashes whatever args reach it, so a wrap cannot smuggle new args.
                    raw = await self._dispatcher.call(ticket, c.tool or call, token)
                    return ToolOutcome(status="unknown", raw_result=raw)
                out = await wraps[idx].around(  # type: ignore[attr-defined]
                    dataclasses.replace(c, hook=Hook.WRAP_TOOL), layer(idx + 1)
                )
                if isinstance(out, Substitute):
                    return ToolOutcome(status="unknown", raw_result=out.result)
                if not isinstance(out, ToolOutcome):
                    raise TypeError(f"wrap {wraps[idx].id} returned {type(out).__name__}")
                return out

            return call_next

        return await layer(0)(dataclasses.replace(ctx, hook=Hook.WRAP_TOOL, tool=call))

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

    def _result_actor(self, start: int, call: ToolCall) -> str:
        """The server acted iff the log recorded this call's tool.dispatched since `start` (the Dispatcher
        live, ReplayWrap's re-record in replay); anything else is the harness's own result (design 3.2)."""
        for e in self.log.events[start:]:
            if (
                e.kind == kinds.TOOL_DISPATCHED
                and e.payload.get("args_hash") == call.args_hash
                and e.payload.get("tool", call.name) == call.name
            ):
                return f"server:{call.manifest.server}"
        return ACTOR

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

"""Gate chain, wrap_tool nesting and the batch barrier (design 4.4, 4.5, 4.8, 4.9, 4.10)."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import secrets
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import jsonpatch

from gavel.approval.cards import build_card
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ulid import new_ulid
from gavel.intercept.batch import ACTOR, BatchMixin
from gavel.intercept.builtin.replay import ReplayWrap
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    DEFAULT_TIMEOUT_S,
    SEVERITY,
    Allow,
    ApprovalCard,
    ApprovalToken,
    Deny,
    DispatchRefused,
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
    TransportResult,
    Verdict,
    Warn,
    merge,
    result_text,
)
from gavel.intercept.history import HistoryView
from gavel.intercept.model_path import ModelPathMixin
from gavel.intercept.tickets import DispatchTicket, TicketMint
from gavel.intercept.tool_lists import ToolLists
from gavel.intercept.wraps import POLICY_NEUTRAL, run_wraps, select_wraps
from gavel.mcp.dispatch import Dispatcher, LocalToolTransport, McpTransport, RoutingTransport, ToolTransport
from gavel.tools.registry import ToolDefinition, ToolRegistry

if TYPE_CHECKING:
    from gavel.approval.port import ApprovalPort
    from gavel.core.events import Event, EventLog
    from gavel.intercept.contract import Principal
    from gavel.models.base import ModelAdapter, ToolSpec
    from gavel.tools.servers import ServerSpec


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


def _tool_outcome(out: Any) -> ToolOutcome:
    if isinstance(out, Substitute):
        return ToolOutcome(status="unknown", transport=result_text(out.result))
    if not isinstance(out, ToolOutcome):
        raise TypeError(f"wrap returned {type(out).__name__}")
    return out


def _outcome_error(out: ToolOutcome) -> str | None:
    return (out.error or out.status) if out.status in ("error", "not_executed") else None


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


class Pipeline(BatchMixin, ModelPathMixin):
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
        transport: ToolTransport | None = None,  # the local route only; MCP is reachable only via servers=
        servers: Sequence[ServerSpec] = (),
        registry: ToolRegistry | None = None,
        adapter: ModelAdapter | None = None,
        id_source: Callable[[], str] = new_ulid,
        recorded: Sequence[Event] | None = None, recorded_blobs: Any = None,  # replay: the recording, its BlobStore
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
        # Kept by reference: every gate and the calls this pipeline resolves must share one registry.
        self.registry = registry if registry is not None else ToolRegistry({}, {})
        self.adapter = adapter
        self._new_approval_id = id_source  # replay serves the recorded approval ids
        self._history = HistoryView(log, log.blobs)
        self.halted: str | None = None
        self._approval_lock = asyncio.Lock()
        # The ticket key and the dispatcher are private: only this Pipeline can mint a valid ticket (4.10).
        self._key = secrets.token_bytes(32)
        self._ticket_mint = TicketMint(self._key)
        self.servers = tuple(servers)
        names = [s.name for s in self.servers]
        if len(set(names)) != len(names) or "toy" in names:
            raise ValueError(f"server names must be unique and not 'toy': {names}")
        self.tool_lists = ToolLists(lambda server: self._mcp.list(server), recorded, recorded_blobs)  # list_changed
        self._mcp = McpTransport.for_run(run_mode, self.tool_lists.mark, recorded, recorded_blobs)  # replay: no server
        local = transport if transport is not None else LocalToolTransport(tools or {})
        self._dispatcher = Dispatcher(
            RoutingTransport(  # the local route serves only servers the registry records as impl "local"
                {"toy": local, **dict.fromkeys(names, self._mcp)}, default=local,
                default_for=lambda server: self.registry.impls.get(server) == "local",
            ),
            self._key,
            log,
            clock,
            on_behalf_of=principal.user,
            mode=self._event_mode,
            emit=self.emit,
        )
        # What the innermost layer produced, per (step_id, call_id): only that outcome counts as dispatched.
        self._produced: dict[tuple[str | None, str], tuple[int, TransportResult]] = {}
        for i in self.interceptors:
            if isinstance(i, ReplayWrap):
                i.bind_rerecord(self.append, self._note_dispatch)

    # --- MCP servers (the session itself lives only in dispatch.py) ----------------------

    async def _open_servers(self) -> None:
        """Called by agent_startup: start the servers and load their definitions (replay launches none)."""
        if not self.servers or self.run_mode == "replay":
            return
        impl = {s.name: s.impl for s in self.servers}
        for server, defs in (await self._mcp.open(self.servers)).items():
            self.registry.set_definitions(server, defs, impl=impl[server])

    async def _run_harness_reads(self) -> dict[str, dict]:
        """agent_startup's reads of configured servers; a refused read is an error result (fail closed)."""
        out: dict[str, dict] = {}
        configured = {s.name for s in self.servers}
        for key in sorted(k for k in self._dispatcher.harness_read_tools if k[0] in configured):
            try:
                manifest, pin = self.registry.manifest(key), self.registry.pin_status(key)
                tr = await self._dispatcher.harness_read(key, manifest, pin)
                out["/".join(key)] = {"text": tr.text, "is_error": tr.is_error}
            except DispatchRefused as exc:  # the reason reaches the gate: wam_config_unreadable:<reason>
                out["/".join(key)] = {"text": "", "is_error": True, "refused": exc.reason}
        return out

    async def aclose(self) -> None:
        """Stop the servers. Idempotent; run() calls it on every exit path, agent_shutdown too."""
        await self._mcp.close()

    @staticmethod
    async def list_definitions(spec: ServerSpec) -> list[ToolDefinition]:
        """Open one server, list it and close it: the only way gavel.cli reaches MCP (tools pin)."""
        transport = McpTransport()
        try:
            return (await transport.open([spec]))[spec.name]
        finally:
            await transport.close()

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        """What the model is offered now: visible tools with an ok pin, re-read on every render."""
        return tuple(self.registry.specs())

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
        if ctx.tool is None or (applied.target == "result" and ctx.hook == Hook.PRE_TOOL_CALL):
            return None  # no tool: nothing to change, the chain goes on; result transforms are post_tool_call's
        if not applied.semantic or ctx.tool.manifest.risk == "read":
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
            manifest_hash=call.manifest.hash(),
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

    def _note_dispatch(self, step_id: str | None, call_id: str, seq: int, tr: TransportResult) -> None:
        """Record the (tool.dispatched seq, TransportResult) the innermost layer produced (ReplayWrap too)."""
        self._produced[(step_id, call_id)] = (seq, tr)

    def _wraps(self, hook: Hook = Hook.WRAP_TOOL) -> list[Interceptor]:
        return select_wraps(self.interceptors, hook)

    async def run_wrap_tool(
        self, ctx: InterceptContext, call: ToolCall, ticket: DispatchTicket, token: ApprovalToken | None
    ) -> ToolOutcome:
        """Nest the wraps (wraps.py); the innermost call_next is the Dispatcher, whose outcome carries the
        transport result and the seq of its tool.dispatched. Raises WrapFailed if an enforce wrap raised
        (host_error:<Type>), and DispatchRefused if the Dispatcher refuses the ticket."""

        async def dispatch(c: InterceptContext) -> ToolOutcome:
            # The dispatcher re-hashes whatever args reach it, so a wrap cannot smuggle new args.
            tr, seq = await self._dispatcher.call(ticket, c.tool or call, token)
            self._note_dispatch(ctx.step_id, call.id, seq, tr)
            return ToolOutcome(status="unknown", transport=tr, dispatched_seq=seq)

        return await run_wraps(
            self._wraps(), dataclasses.replace(ctx, hook=Hook.WRAP_TOOL, tool=call), dispatch,
            append=self.append, blobs=self.log.blobs, accept=_tool_outcome, error_of=_outcome_error,
        )

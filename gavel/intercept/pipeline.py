"""Gate chain, wrap_tool nesting and the batch barrier (design 4.4, 4.5, 4.8, 4.9, 4.10)."""

from __future__ import annotations

import asyncio
import dataclasses
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.types import ExecutorPorts, ReplayNeedsRecordedClock
from gavel.core.ulid import new_ulid
from gavel.intercept.approvals import ApprovalMixin
from gavel.intercept.batch import BatchMixin
from gavel.intercept.contract import (
    ApprovalToken,
    DispatchRefused,
    Hook,
    InterceptContext,
    Interceptor,
    ReplayDivergence,
    Substitute,
    ToolCall,
    ToolOutcome,
    TransportResult,
    result_text,
)
from gavel.intercept.eventing import EventingMixin
from gavel.intercept.floor import floor_refusal
from gavel.intercept.gates import GateChainMixin
from gavel.intercept.history import HistoryView
from gavel.intercept.model_path import ModelPathMixin
from gavel.intercept.tickets import DispatchTicket, TicketMint
from gavel.intercept.tool_lists import REFUSAL_ID, REFUSAL_REASON, ToolLists
from gavel.intercept.wraps import run_wraps, select_wraps
from gavel.mcp.dispatch import Dispatcher, LocalToolTransport, McpTransport, RoutingTransport, ToolTransport
from gavel.tools.display import views_for
from gavel.tools.host_mode import check_pipeline
from gavel.tools.registry import ToolDefinition, ToolRegistry, validate_policy_refs

if TYPE_CHECKING:
    from gavel.approval.port import ApprovalPort
    from gavel.change.types import ChangeExecutor
    from gavel.core.events import Event, EventLog
    from gavel.core.views import ResultView
    from gavel.intercept.contract import Principal
    from gavel.models.base import ModelAdapter, ToolSpec
    from gavel.tools.servers import ServerSpec


def _tool_outcome(out: Any) -> ToolOutcome:
    if isinstance(out, Substitute):
        return ToolOutcome(status="unknown", transport=result_text(out.result))
    if not isinstance(out, ToolOutcome):
        raise TypeError(f"wrap returned {type(out).__name__}")
    return out


def _outcome_error(out: ToolOutcome) -> str | None:
    return (out.error or out.status) if out.status in ("error", "not_executed") else None


def _tool_replaced(out: ToolOutcome, inner: ToolOutcome | None) -> bool:
    """A wrap that only annotates (keeps the inner transport result) is not a substitute."""
    return inner is None or out.transport is not inner.transport


class Pipeline(BatchMixin, ApprovalMixin, GateChainMixin, EventingMixin, ModelPathMixin):
    def __init__(
        self,
        interceptors: Sequence[Interceptor],
        log: EventLog,
        principal: Principal,
        approval_port: ApprovalPort | None,
        run_mode: Literal["live", "replay", "bench"] = "live",
        *,
        clock: Callable[[], float] = time.time,
        dispatch_clock: Callable[[], float] | None = None,  # the Dispatcher's expiry-check clock (default: clock)
        max_escalations: int = 5,
        tools: Mapping[str, Callable[[dict], Any]] | None = None, artifacts: bool = False,
        transport: ToolTransport | None = None,  # the local route only; MCP is reachable only via servers=
        servers: Sequence[ServerSpec] = (),
        registry: ToolRegistry | None = None,
        adapter: ModelAdapter | None = None,
        id_source: Callable[[], str] = new_ulid,
        recorded: Sequence[Event] | None = None, recorded_blobs: Any = None,  # replay: the recording, its BlobStore
        origin_run_id: str | None = None,  # replay: the recorded run id, for intent keys (Task 12a)
        executor: ChangeExecutor | None = None,  # live/bench default InProcessChangeExecutor; replay_exact the replay one
        recorded_timeouts: Mapping[tuple[Any, ...], frozenset[int]] | None = None,  # replay: gates.py, plan C9
    ) -> None:
        """tools.listed (startup and mid-run) is written through self.append, so observers see it; its
        on_behalf_of is this Pipeline's principal.user, which cmd_run and replay_exact build from the same
        string as run()'s principal."""
        self.interceptors = tuple(interceptors)
        self.log = log
        self.principal = principal
        self.approval_port = approval_port
        self.run_mode = run_mode
        if recorded_timeouts and run_mode != "replay":
            raise ValueError("recorded_timeouts serves a recording: replay only (plan C9)")
        self.recorded_timeouts, self._evaluations, self.served_timeouts = dict(recorded_timeouts or {}), {}, 0
        # The envelope allows live|replay|shadow: a bench run is recorded as live.
        self._event_mode = "live" if run_mode == "bench" else run_mode
        self.clock = clock
        self.max_escalations = max_escalations
        self.escalations_requested = 0
        # Kept by reference: every gate and the calls this pipeline resolves must share one registry.
        self.registry = registry if registry is not None else ToolRegistry({}, {})
        validate_policy_refs(self.registry)  # a deny naming an unknown list refuses to build (PolicyError)
        check_pipeline(self.registry, servers, run_mode)  # read-only host mode, Lock 4 (M4a C1-C3)
        self.adapter = adapter
        self._new_approval_id = id_source  # replay serves the recorded approval ids
        self.origin_run_id = origin_run_id
        self._history = HistoryView(log, log.blobs)
        self.halted: str | None = None
        self._approval_lock = asyncio.Lock()
        # The ticket key and the dispatcher are private: only this Pipeline can mint a valid ticket (4.10).
        self._key = secrets.token_bytes(32)
        self._ticket_mint = TicketMint(self._key)
        self.servers = tuple(servers)
        names = [s.name for s in self.servers]
        if len(set(names)) != len(names) or {"toy", "gavel"} & set(names):  # the local servers' names
            raise ValueError(f"server names must be unique and not 'toy' or 'gavel': {names}")
        self.tool_lists = ToolLists(lambda server: self._mcp.list(server), recorded, recorded_blobs)  # list_changed
        # Replay: one RecordedTransport is innermost for every route (decision 1); no server, no local tool runs.
        self._mcp = McpTransport.for_run(run_mode, self.tool_lists.mark, recorded, recorded_blobs, log.events)
        tools = self._with_artifacts(tools, artifacts, transport)  # C10: read_artifact and grep_artifact, over this log
        local = transport if transport is not None else LocalToolTransport(tools)
        if run_mode == "replay":
            local = self._mcp
        self._dispatcher = Dispatcher(
            RoutingTransport(  # the local route serves only servers the registry records as impl "local"
                {"toy": local, **dict.fromkeys(names, self._mcp)}, default=local,
                default_for=lambda server: self.registry.impls.get(server) == "local",
            ),
            self._key,
            log,
            dispatch_clock if dispatch_clock is not None else clock,
            on_behalf_of=principal.user,
            mode=self._event_mode,
            write=self._append_as,  # through the per-call buffers; a harness read's result keeps actor server:<name>
            notify=self.emit,
            origin_run_id=origin_run_id if origin_run_id is not None else log.run_id,  # intent keys (D9)
            read_only_servers=frozenset(s.name for s in self.servers if s.read_only),  # Lock 3 (M4a C2)
        )
        # What the innermost layer produced, per (step_id, call_id): only that outcome counts as dispatched.
        self._produced: dict[tuple[str | None, str], tuple[int, TransportResult]] = {}
        # The safe-change seam (design 4.11): it reads and acts only through these ports (a second bind raises).
        # A replay without executor= gets a clock that refuses: it never settles on MonotonicClock (C12).
        self.executor = executor if executor is not None else InProcessChangeExecutor(
            self.registry, clock=ReplayNeedsRecordedClock() if run_mode == "replay" else None)
        # One executor per run (C10): a LedgerGate over another executor's (empty) ledger would fail open.
        if any(getattr(i, "executor", self.executor) is not self.executor for i in self.interceptors):
            raise ValueError("an interceptor holds another executor: pass the Pipeline the same executor=")
        self.executor.bind(ExecutorPorts(
            read=self._probe_read, act=self._harness_action, append=self.append, put_blob=self.log.blobs.put_json,
            put_bytes=self.log.blobs.put,
            origin_run_id=origin_run_id if origin_run_id is not None else log.run_id,
        ))

    # --- MCP servers (the session itself lives only in dispatch.py) ----------------------

    async def _open_servers(self) -> None:
        """Called by agent_startup: start the servers and load their definitions (replay launches none)."""
        if not self.servers or self.run_mode == "replay":
            return
        impl = {s.name: s.impl for s in self.servers}
        for server, defs in (await self._mcp.open(self.servers)).items():
            self.registry.set_definitions(server, defs, impl=impl[server])

    async def _run_harness_reads(self, at: str) -> dict[str, dict]:
        """The configured servers' harness reads declared for `at` (manifest harness_read; owner decision 2), keyed
        "server/tool". A refused read, or a tool its server does not define (never sent), is an error entry, so
        a gate that needs it fails closed."""
        out: dict[str, dict] = {}
        configured = {s.name for s in self.servers}
        for key in (k for k in self.registry.harness_reads(at) if k[0] in configured):
            if key not in self.registry.definitions:
                out["/".join(key)] = {"text": "", "is_error": True, "refused": "not_defined"}
                continue
            try:
                tr = await self._probe_read(key, None, reason=at)
                out["/".join(key)] = {"text": tr.text, "is_error": tr.is_error}
            except DispatchRefused as exc:  # the reason reaches the gate: wam_config_unreadable:<reason>
                out["/".join(key)] = {"text": "", "is_error": True, "refused": exc.reason}
        return out

    async def _probe_read(self, key: tuple[str, str], args: dict | None, reason: str = "probe") -> TransportResult:
        """Every harness read: the executor's probe reads (reason "probe"; owner decision 2, D7) and the startup and
        shutdown ones. The floor's host check (M4a C2 Locks 2, 5), then the Dispatcher; a refusal is logged, then raises."""
        manifest, pin = self.registry.manifest(key), self.registry.pin_status(key)
        return await self._logged_harness_read(key, args, reason, lambda: self._dispatcher.harness_read(
            key, manifest, pin, args, reason=reason))

    async def _harness_action(
        self, call: ToolCall, *, step_id: str | None, rollback_of: ToolCall
    ) -> tuple[TransportResult, int]:
        """A rollback action (design 6.7): the structural floor (an inverse tool need not be model-visible, C20),
        a purpose="rollback" ticket with no approval, then the executor's dispatch (its own ledger entry and the
        same-resource backstop) and the Dispatcher, which checks it is an inverse tool of rollback_of's manifest.
        No gate runs: the human approved the original call, and the inverse was derived before it executed."""
        if (refusal := floor_refusal(call, self.registry, visible_only=False)) is not None:
            await self._append_deny("pipeline_floor@1", refusal[0], call.args_hash, self._tool_ctx(step_id), call.name,
                                    call.id)
            raise DispatchRefused(refusal[0])
        ticket = self._ticket_mint.mint(call, None, self.log.run_id, step_id, purpose="rollback")
        timeout_s = next((s.call_timeout_s for s in self.servers if s.name == call.server), None)

        async def send(hook: Any) -> tuple[TransportResult, int]:
            return await self._dispatcher.call(ticket, call, None, step_id=step_id, ledger=hook, timeout_s=timeout_s,
                                               rollback_of=rollback_of.manifest)

        d = await self.executor.dispatch(call, None, None, send, step_id=step_id)
        return d.transport, d.dispatched_seq

    def final_report(self) -> dict:
        """The ledger's verified / unverified / unknown lists for run.finished (6.9, B9); {} with no entry.
        Never raises: an unreadable ledger is reported as such, never as an empty one."""
        try:
            ledger = self.executor.ledger
            return {"ledger": ledger.report()} if len(ledger) else {}
        except Exception as exc:  # noqa: BLE001 - the run is being sealed: say what failed, fail closed
            return {"ledger": {"error": f"{type(exc).__name__}: {exc}"}}

    @property
    def replay_divergence(self) -> ReplayDivergence | None:
        """Replay: the first transport call the recording could not serve (replay_exact raises it)."""
        return getattr(self._mcp, "divergence", None)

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

    @property
    def views(self) -> dict[str, ResultView]:
        """How each tool's results are shown to the model (C9): from the run's manifests, so fixed for the run."""
        return views_for(self.registry)

    # --- wrap_tool nesting and dispatch -------------------------------------------------

    def _wraps(self, hook: Hook = Hook.WRAP_TOOL) -> list[Interceptor]:
        return select_wraps(self.interceptors, hook)

    async def run_wrap_tool(
        self, ctx: InterceptContext, call: ToolCall, ticket: DispatchTicket, token: ApprovalToken | None
    ) -> ToolOutcome:
        """Nest the wraps (wraps.py); the innermost call_next is the Dispatcher, whose outcome carries the
        transport result and the seq of its tool.dispatched. Raises WrapFailed if an enforce wrap raised
        (host_error:<Type>), and DispatchRefused if the Dispatcher refuses the ticket or the server's tool list
        changed since this batch was gated (checked here, after every wrap's own I/O: tool_list_changed)."""

        async def dispatch(c: InterceptContext) -> ToolOutcome:
            final = c.tool or call  # a transform or a human edit may have changed it since the batch floor
            timeout_s = next((s.call_timeout_s for s in self.servers if s.name == final.server), None)

            async def send(hook: Any) -> tuple[TransportResult, int]:
                # The re-checks run inside send, so a refusal here cancels the executor's entry (C8).
                if self.tool_lists.refuses(call.server, ctx.step_id, call.id, replay=self.run_mode == "replay"):
                    # list_changed heard after this batch was gated: never send a call gated on the old list
                    await self._append_deny(REFUSAL_ID, REFUSAL_REASON, call.args_hash, ctx, call.name, call.id)
                    raise DispatchRefused(REFUSAL_REASON)
                if (refusal := floor_refusal(final, self.registry)) is not None:
                    await self._append_deny("pipeline_floor@1", refusal[0], final.args_hash, ctx, final.name, call.id)
                    raise DispatchRefused(refusal[0])
                # The dispatcher re-hashes whatever args reach it, so a wrap cannot smuggle new args.
                return await self._dispatcher.call(ticket, final, token, step_id=ctx.step_id, ledger=hook,
                                                   timeout_s=timeout_s)

            if call.manifest.risk == "read" and final.manifest.risk == "read":
                tr, seq = await send(None)  # reads go straight to the Dispatcher, with no ledger
            else:  # the executor opens the call's ledger entry and hands its hook to the Dispatcher (6.8)
                d = await self.executor.dispatch(final, token, self.executor.snapshot_for(ctx.step_id, call.id),
                                                 send, step_id=ctx.step_id)
                tr, seq = d.transport, d.dispatched_seq
            self._produced[(ctx.step_id, call.id)] = (seq, tr)  # only this outcome counts as dispatched
            return ToolOutcome(status="unknown", transport=tr, dispatched_seq=seq)

        return await run_wraps(
            self._wraps(), dataclasses.replace(ctx, hook=Hook.WRAP_TOOL, tool=call), dispatch,
            append=self.append, blobs=self.log.blobs, accept=_tool_outcome, error_of=_outcome_error,
            replaced=_tool_replaced,
        )

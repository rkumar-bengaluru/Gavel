"""The Pipeline's model path and lifecycle hooks (design 9.1): the model and lifecycle half of GovernedPort.

Mixed into Pipeline, which owns the gate chain (run_gates), the event log and the dispatcher.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.ports import PipelineHalted, Stop, ToolResult
from gavel.intercept.bundle import BundleMissing, check_bundle
from gavel.intercept.contract import Deny, Escalate, Halt, Hook, InterceptContext, Substitute
from gavel.intercept.elevation import host_facts
from gavel.intercept.wraps import POLICY_NEUTRAL, WrapFailed, run_wraps
from gavel.models.base import ModelRequest, ModelResponse
from gavel.tools.artifacts import artifact_tools
from gavel.tools.host_mode import ARTIFACT_SERVER, host_allows
from gavel.tools.registry import DuplicateVisibleTool

if TYPE_CHECKING:
    from gavel.core.budgets import BudgetState
    from gavel.intercept.contract import Interceptor
    from gavel.intercept.gates import GateResult
    from gavel.intercept.tool_lists import ToolLists
    from gavel.models.base import ModelAdapter, ToolCallReq
    from gavel.tools.registry import ToolRegistry


def _stop_verdict(res: GateResult) -> Deny | Halt | None:
    """A Deny or Halt stops a non-tool hook. Escalate has no approval path outside pre_tool_call, so it
    fails closed as a Deny. Transforms and Substitutes at these hooks are ignored (abstain) in M2."""
    v = res.verdict
    if isinstance(v, Deny | Halt):
        return v
    if isinstance(v, Escalate):
        return Deny(f"unsupported_escalation:{v.reason}")
    return None


def _model_response(out: Any) -> ModelResponse:
    if isinstance(out, Substitute):
        return ModelResponse.model_validate(out.result)
    if not isinstance(out, ModelResponse):
        raise TypeError(f"wrap returned {type(out).__name__}")
    return out


class ModelPathMixin:
    # Provided by Pipeline.
    interceptors: tuple[Interceptor, ...]
    run_mode: str
    adapter: ModelAdapter | None
    halted: str | None
    append: Callable[..., Awaitable[Any]]
    run_gates: Callable[[Hook, InterceptContext], Awaitable[GateResult]]
    tool_batch: Callable[..., Awaitable[list[ToolResult]]]
    _ctx: Callable[..., InterceptContext]
    _wraps: Callable[[Hook], list[Interceptor]]
    log: Any
    principal: Any
    specs: Any
    registry: ToolRegistry
    servers: tuple[Any, ...]
    _event_mode: str
    _open_servers: Callable[[], Awaitable[None]]
    tool_lists: ToolLists
    _run_harness_reads: Callable[..., Awaitable[dict[str, dict]]]
    escalate_reconciled: Callable[[str | None], Awaitable[bool]]
    aclose: Callable[[], Awaitable[None]]
    executor: Any
    views: Any
    artifacts: bool
    approval_port: Any

    async def _gate(self, hook: Hook, step_id: str | None = None, **kw: Any) -> Deny | Halt | None:
        return _stop_verdict(await self.run_gates(hook, self._ctx(hook, step_id, **kw)))

    async def _gate_or_halt(self, hook: Hook, step_id: str | None = None, **kw: Any) -> None:
        stop = await self._gate(hook, step_id, **kw)
        if stop is not None:
            raise PipelineHalted(stop.reason)

    # --- lifecycle ----------------------------------------------------------------------

    async def agent_startup(self) -> None:
        """Open the MCP servers, write manifest.loaded, tools.listed and (for a server launched with a WinSim fault)
        fault.armed, refuse to start unless the required bundle is present (design 4.5), halt `read_only_host:<names>` if read-only
        host mode would offer a tool host_allows rejects (M4a C2 Lock 4), do the harness reads (WAM's config_get), then run the agent_startup
        gates with their results as attrs["harness_reads"]. tools.listed goes through self.append, so
        observers see it. A replay opens no server: the recording's definitions fill the registry, and the
        harness reads are served from the recording (RecordedTransport)."""
        if self.run_mode == "replay":
            self._load_recorded_servers()
        else:
            await self._open_servers()
        events = [(kinds.MANIFEST_LOADED, self.registry.loaded_payload(), None)]
        for payload, defs in self.registry.listed():
            events.append((kinds.TOOLS_LISTED, payload, {"definitions": self.log.blobs.put_json(defs)}))
        for s in self.servers:  # D10: from the launch facts, so a replay writes the same from the recorded ones
            launch = dict(s.launch)
            if launch.get("fault", "clean") != "clean":
                armed = {"server": s.name, "fault": launch["fault"], "slot": launch.get("fault_slot"), "seed": launch.get("seed")}
                events.append((kinds.FAULT_ARMED, armed, None))
        for kind, payload, blobs in events:
            await self.append(kind, payload, blobs=blobs)
        try:
            self.registry.check_unique()
        except DuplicateVisibleTool as exc:
            await self.append(kinds.RUN_FINISHED, {"status": "refused_to_start", "duplicates": exc.names})
            self.log.sync()
            raise
        try:
            check_bundle(self.interceptors, self.run_mode, self.servers)  # type: ignore[arg-type]
        except BundleMissing as exc:
            await self.append(kinds.RUN_FINISHED, {"status": "refused_to_start", "missing": exc.missing})
            self.log.sync()
            raise
        await self._startup_checks(None)
        await self.executor.inherit()  # D19: after the startup gates, never on a restart; F3: escalate only
        if await self.escalate_reconciled(None):
            raise PipelineHalted(self.halted or "escalated")

    async def after_restart(self, server: str) -> None:
        """D16, F15: a restarted server's requested and wam_pending entries expire, then _startup_checks for it (with
        attrs["restart"]). A Halt halts the run."""
        await self.executor.on_server_restarted(server)
        await self._startup_checks(server)

    async def _startup_checks(self, only: str | None) -> None:
        """Lock 4 over everything visible, the startup harness reads of every server (or `only`) with their host
        facts (D25), then the agent_startup gates."""
        if self.registry.read_only_host:  # Lock 4 (M4a C2): nothing host_allows rejects may ever be offered
            visible = self.registry.visible().items()
            if unsafe := sorted(n for n, k in visible if not host_allows(k, self.registry.manifest(k))):
                raise PipelineHalted("read_only_host:" + ",".join(unsafe))
        reads = await self._run_harness_reads("startup", only)  # replay: a read the recording cannot serve raises
        for server, facts in host_facts(reads).items():  # D25: each target's recorded elevation, for gate and precheck
            self.executor.set_host_facts(server, facts)
        servers = {s.name: s.impl for s in self.servers if only in (None, s.name)}  # wam_config keys on these (C13)
        attrs = {"harness_reads": reads, "servers": servers, **({"restart": only} if only else {})}
        await self._gate_or_halt(Hook.AGENT_STARTUP, attrs=attrs)

    def _load_recorded_servers(self) -> None:
        """Replay: each configured server's definitions as its recorded startup tools.listed lists them."""
        for change in self.tool_lists.startup({s.name for s in self.servers}):
            self.registry.set_definitions(change.server, change.definitions, impl=change.impl)

    async def input(self, task: str) -> str:
        await self._gate_or_halt(Hook.INPUT, attrs={"task": task})
        return task

    async def loop_tick(self, state: BudgetState) -> Stop | None:
        """Stop(reason) for a merged Halt or Deny (BudgetGate halts with "budget:<name>"), else None. The decisions
        carry the id of the step they gate (plan C8)."""
        stop = await self._gate(Hook.LOOP_TICK, f"step-{state.steps + 1}", attrs={"budget_state": state})
        return Stop(stop.reason) if stop is not None else None

    async def output(self, text: str) -> str:
        await self._gate_or_halt(Hook.OUTPUT, attrs={"text": text})
        return text

    def fingerprint(self) -> dict:
        """config.port for run.started (design 3.5): the active interceptors (policy-neutral wraps are left
        out so a replay's fingerprint equals the live one), the manifest bundle and pin hashes, and the
        servers' portable launch facts (ServerSpec.fingerprint: no machine paths)."""
        rows = [
            {"id": i.id, "version": i.version, "mode": i.mode, "kind": str(i.kind), "priority": i.priority}
            for i in self.interceptors
            if i.id not in POLICY_NEUTRAL
        ]
        return {
            "interceptors": sorted(rows, key=lambda r: (r["id"], r["version"])),
            "manifest_bundle_hash": self.registry.bundle_hash(),
            "pins_hash": self.registry.pins_hash(),
            "policy_lists_hash": self.registry.lists.hash(),
            "policy_rules_hash": self.registry.rules.hash(),  # M4b-1 (D4); a recording without it is refused (D5)
            "servers": [s.fingerprint() for s in self.servers],
            "executor": self.executor.fingerprint(),
            "artifacts": self.artifacts,  # C10: replay builds the Pipeline and registry with the same value
            "approval_port": self.approval_port is not None,  # M4a T12: replay builds no port when false
        }

    def _with_artifacts(self, tools: Mapping[str, Callable[[dict], Any]] | None, on: bool, transport: Any) -> dict:
        """The local tools: `tools`, plus the two artifact tools when `on` (`gavel run`; C10). They read this
        Pipeline's log when called and run on its local route, so the Dispatcher logs them (replay serves them).
        ValueError when `on` disagrees with the registry (`local_registry(..., artifacts=)` defines server `gavel`
        as impl local), or when a custom transport would replace the local route that runs them."""
        if on != (self.registry.impls.get(ARTIFACT_SERVER) == "local"):
            raise ValueError(f"artifacts={on} but the registry {'lacks' if on else 'defines'} the artifact tools: "
                             "build it with local_registry(..., artifacts=) set the same")
        if on and transport is not None:
            raise ValueError("artifacts=True needs the local route: pass tools=, not transport=")
        self.artifacts = on
        if not on:
            return dict(tools or {})
        return {**(tools or {}), **artifact_tools(lambda: self.log.events, self.views)}

    async def agent_shutdown(self) -> None:
        """The harness reads declared for shutdown, then the agent_shutdown gates with them as
        attrs["harness_reads"] (nothing left to stop; decisions are only logged), then close the servers."""
        try:
            reads = await self._run_harness_reads("shutdown")
            await self._gate(Hook.AGENT_SHUTDOWN, attrs={"harness_reads": reads})
        finally:
            await self.aclose()

    # --- model call and tool batch -------------------------------------------------------

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse:
        """pre_model_call gates -> gavel.wrap_model wraps -> adapter -> post_model_call gates."""
        ctx = self._ctx(Hook.PRE_MODEL_CALL, step_id, model_request=req.model_dump(mode="json"))
        stop = _stop_verdict(await self.run_gates(Hook.PRE_MODEL_CALL, ctx))
        if stop is not None:
            raise PipelineHalted(stop.reason)
        resp = await self.run_wrap_model(ctx, req)
        post = dataclasses.replace(ctx, model_response=resp.model_dump(mode="json"))
        stop = _stop_verdict(await self.run_gates(Hook.POST_MODEL_CALL, post))
        if stop is not None:
            raise PipelineHalted(stop.reason, response=resp)  # the loop records the response, then halts
        return resp

    async def run_wrap_model(self, ctx: InterceptContext, req: ModelRequest) -> ModelResponse:
        """Nest the model wraps (wraps.py); the innermost call_next is the adapter. A wrap may return a
        ModelResponse or a Substitute holding a ModelResponse dump (ModelCacheWrap). In replay the adapter is the
        RecordedAdapter, so every wrap runs as it did live. A raising
        enforce wrap halts the run with host_error:<Type>."""

        async def complete(_c: InterceptContext) -> ModelResponse:
            if self.adapter is None:
                raise RuntimeError("no model adapter configured")
            return await self.adapter.complete(req)

        try:
            return await run_wraps(
                self._wraps(Hook.WRAP_MODEL), dataclasses.replace(ctx, hook=Hook.WRAP_MODEL), complete,
                append=self.append, blobs=self.log.blobs, accept=_model_response,
            )
        except WrapFailed as exc:
            raise PipelineHalted(exc.reason) from exc

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]:
        """GovernedPort: the loop's name for tool_batch."""
        return await self.tool_batch(calls, step_id=step_id)


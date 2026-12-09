"""The Pipeline's model path and lifecycle hooks (design 9.1): the loop's ModelCaller and Lifecycle.

Mixed into Pipeline, which owns the gate chain (run_gates), the event log and the dispatcher.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.ports import PipelineHalted, ToolResult
from gavel.intercept.bundle import BundleMissing, check_bundle
from gavel.intercept.contract import Allow, Deny, Escalate, Halt, Hook, InterceptContext, Substitute, Verdict
from gavel.models.base import ModelRequest, ModelResponse

if TYPE_CHECKING:
    from gavel.core.budgets import BudgetState
    from gavel.intercept.contract import Interceptor
    from gavel.intercept.pipeline import GateResult
    from gavel.models.base import ModelAdapter, ToolCallReq


def _stop_verdict(res: GateResult) -> Deny | Halt | None:
    """A Deny or Halt stops a non-tool hook. Escalate has no approval path outside pre_tool_call, so it
    fails closed as a Deny. Transforms and Substitutes at these hooks are ignored (abstain) in M2."""
    v = res.verdict
    if isinstance(v, Deny | Halt):
        return v
    if isinstance(v, Escalate):
        return Deny(f"unsupported_escalation:{v.reason}")
    return None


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

    async def _gate(self, hook: Hook, step_id: str | None = None, **kw: Any) -> Deny | Halt | None:
        return _stop_verdict(await self.run_gates(hook, self._ctx(hook, step_id, **kw)))

    async def _gate_or_halt(self, hook: Hook, step_id: str | None = None, **kw: Any) -> None:
        stop = await self._gate(hook, step_id, **kw)
        if stop is not None:
            raise PipelineHalted(stop.reason)

    # --- lifecycle ----------------------------------------------------------------------

    async def agent_startup(self) -> None:
        """Refuse to start unless the required bundle is present (design 4.5), then agent_startup gates."""
        try:
            check_bundle(self.interceptors, self.run_mode)  # type: ignore[arg-type]
        except BundleMissing as exc:
            await self.append(kinds.RUN_FINISHED, {"status": "refused_to_start", "missing": exc.missing})
            self.log.sync()
            raise
        await self._gate_or_halt(Hook.AGENT_STARTUP)

    async def input(self, task: str) -> str:
        await self._gate_or_halt(Hook.INPUT, attrs={"task": task})
        return task

    async def loop_tick(self, state: BudgetState) -> Verdict:
        """The merged loop_tick verdict (BudgetGate halts with "budget:<name>")."""
        return await self._gate(Hook.LOOP_TICK, attrs={"budget_state": state}) or Allow()

    async def output(self, text: str) -> str:
        await self._gate_or_halt(Hook.OUTPUT, attrs={"text": text})
        return text

    def interceptors_fingerprint(self) -> list[dict]:
        """The active interceptors for run.started (design 3.5); policy-neutral wraps are left out so a
        replay's fingerprint equals the live one."""
        from gavel.intercept.pipeline import POLICY_NEUTRAL

        rows = [
            {"id": i.id, "version": i.version, "mode": i.mode, "kind": str(i.kind), "priority": i.priority}
            for i in self.interceptors
            if i.id not in POLICY_NEUTRAL
        ]
        return sorted(rows, key=lambda r: (r["id"], r["version"]))

    async def agent_shutdown(self) -> None:
        await self._gate(Hook.AGENT_SHUTDOWN)  # nothing left to stop; decisions are only logged

    # --- ModelCaller / ToolRunner -------------------------------------------------------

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
        """Nest the model wraps (lower priority is outermost); the innermost call_next is the adapter.

        A wrap may return a ModelResponse or a Substitute holding a ModelResponse dump (ReplayWrap,
        ModelCacheWrap); the pipeline validates the dump back into a ModelResponse.
        """
        wraps = self._wraps(Hook.WRAP_MODEL)

        def layer(idx: int) -> Callable[[InterceptContext], Awaitable[ModelResponse]]:
            async def call_next(c: InterceptContext) -> ModelResponse:
                if idx == len(wraps):
                    if self.adapter is None:
                        raise RuntimeError("no model adapter configured")
                    return await self.adapter.complete(req)
                out = await wraps[idx].around(  # type: ignore[attr-defined]
                    dataclasses.replace(c, hook=Hook.WRAP_MODEL), layer(idx + 1)
                )
                if isinstance(out, Substitute):
                    return ModelResponse.model_validate(out.result)
                if not isinstance(out, ModelResponse):
                    raise TypeError(f"wrap {wraps[idx].id} returned {type(out).__name__}")
                return out

            return call_next

        return await layer(0)(dataclasses.replace(ctx, hook=Hook.WRAP_MODEL))

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]:
        """ToolRunner port: the loop's name for tool_batch."""
        return await self.tool_batch(calls, step_id=step_id)


"""Gate chain: ordering, merge, fail-closed, modes and observers (design 4.4, 4.5, 4.9)."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import time
import traceback
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import jsonpatch

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    DEFAULT_TIMEOUT_S,
    SEVERITY,
    Allow,
    ApprovalCard,
    Deny,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Interceptor,
    Kind,
    ToolCall,
    Transform,
    Verdict,
    merge,
)

if TYPE_CHECKING:
    from gavel.core.events import Event, EventLog
    from gavel.intercept.contract import Principal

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


class Pipeline:
    def __init__(
        self,
        interceptors: Sequence[Interceptor],
        log: EventLog,
        principal: Principal,
        approval_port: Any | None,
        run_mode: Literal["live", "replay", "bench"] = "live",
    ) -> None:
        self.interceptors = tuple(interceptors)
        self.log = log
        self.principal = principal
        self.approval_port = approval_port
        self.run_mode = run_mode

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
        event = self.log.append(
            kind,
            payload,
            actor=ACTOR,
            on_behalf_of=self.principal.user,
            mode=self.run_mode,
            **kw,
        )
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
                    mode=self.run_mode,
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
                },
                ctx=ctx,
                blobs=blobs,
            )
            if applied is None:
                continue
            if isinstance(applied, (Halt, Deny)):
                return GateResult(applied, tuple(escalations))
            if isinstance(applied, Transform):
                if applied.target == "result" and hook == Hook.PRE_TOOL_CALL:
                    continue  # result transforms belong to post_tool_call
                src = f"{i.id}@{i.version}"
                if ctx.tool is None:
                    return GateResult(applied, tuple(escalations), src)
                if applied.semantic and ctx.tool.manifest.risk in ("write", "destructive"):
                    new_args = _apply_patch(ctx.tool.args, applied.patch)
                    if new_args is None:
                        return GateResult(Deny("host_error:transform_patch"), tuple(escalations))
                    esc = Escalate(
                        f"semantic_transform:{i.id}",
                        ApprovalCard(
                            tool=ctx.tool.name,
                            args=ctx.tool.args,
                            args_hash=ctx.tool.args_hash,
                            reasons=(applied.reason,),
                            label=APPROVAL_LABEL,
                            preview={"transformed_args": new_args},
                        ),
                    )
                    escalations.append(esc)
                    effective.append(esc)
                    continue
                return GateResult(applied, tuple(escalations), src)
            if isinstance(applied, Escalate):
                escalations.append(applied)
            effective.append(applied)
        return GateResult(merge(effective), tuple(escalations))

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

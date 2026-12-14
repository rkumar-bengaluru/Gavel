"""Wrap nesting for gavel.wrap_model and gavel.wrap_tool, shared by the model and tool paths (design 4.4,
4.5, 4.9).

Wraps nest: the lowest priority is outermost, and the innermost call_next is the adapter or the
Dispatcher. Every wrap, in every mode, gets a memoised call_next: the inner chain runs at most once, and a
second await returns the same result or re-raises the same exception, so no wrap can dispatch twice.

Modes (4.9 applied to wraps):

- off: the wrap is skipped (the caller does not pass it in).
- enforce: the wrap's result is applied.
- shadow: the wrap runs around the call and its result is logged, never applied. A Substitute (or any
  other replacement result) is logged as decision.made{verdict: "Substitute", mode: "shadow",
  effective: "Allow"}; an error result as verdict "Deny"; a pass-through as verdict "Allow" (except the
  POLICY_NEUTRAL wraps, which log nothing on a pass-through). The pipeline then returns the inner chain's own
  result, awaiting the inner chain itself (exactly once) if the wrap never did. A shadow wrap's call_next
  always runs the inner chain with the context the pipeline handed the wrap, so a shadow wrap cannot
  change what is dispatched.

A wrap may define applies_to(ctx) -> bool: where it is false (e.g. the safe-change wraps on a risk: read call)
the wrap is not entered at all, in any mode, and logs nothing; the inner chain runs as if it were absent.

Side-effect rule: a shadow wrap may observe and decide, but it must not change state except through
call_next. ctx.attrs["interceptor_mode"] (the wrap's own mode) is the signal: a wrap that writes anything
(a cache entry, a snapshot) checks it and skips the write under "shadow". M3b's ChangeExecutor raises on
snapshot, dispatch and rollback when called under shadow.

A raising wrap (4.5): an exception from a wrap's own code is decision.made{verdict: "Deny",
reason: "host_error:<Type>"} with a traceback blob. In enforce it is effective "Deny" and run_wraps raises
WrapFailed(reason); the tool path turns that into the error result "error: host_error:<Type>", the model
path into PipelineHalted. A wrong result type or an invalid Substitute dump is the same, with reason
"host_error:invalid_result". In shadow it is effective "Allow" and the inner result is used. Two kinds of
exception propagate unchanged: one re-raised from call_next (the very object the inner chain raised: an
adapter or dispatch failure, or an inner wrap's WrapFailed); in replay that includes the RecordedAdapter's
re-raised recorded outcomes and every ReplayDivergence. A cancelled inner call is never memoised: a later await of the same
call_next raises RuntimeError("inner chain cancelled").
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
import traceback
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.intercept.contract import DispatchRefused, Hook, InterceptContext, Interceptor, Kind, Substitute

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore

INVALID_RESULT = "host_error:invalid_result"
# Infrastructure wraps that change no allow/deny outcome. They are left out of the token policy_hash
# (approvals.py) so a cached run (ModelCacheWrap) binds approvals to the same policy as the live run, and in
# shadow a pass-through logs nothing. Replay has no wrap of its own: it cuts at the adapter and the transport.
# Note: a shadow model_cache *hit* is still logged (Substitute/cache_hit) and would break replay equality;
# the CLI only builds ModelCacheWrap in enforce, so a recorded run never contains one (M3a Task 5 ledger).
POLICY_NEUTRAL = frozenset({"model_cache"})


class WrapFailed(Exception):
    """An enforce-mode wrap raised from its own code; reason is "host_error:<Type>" (design 4.5)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def select_wraps(interceptors: Sequence[Interceptor], hook: Hook) -> list[Interceptor]:
    """The wraps on `hook` that are not off, outermost first: (priority, registration order)."""
    picked = [
        (i.priority, n, i)
        for n, i in enumerate(interceptors)
        if i.kind == Kind.WRAP and hook in i.hooks and i.mode != "off"
    ]
    picked.sort(key=lambda t: (t[0], t[1]))
    return [i for _, _, i in picked]


class _Once:
    """A call_next that runs the inner chain at most once; later awaits share its result or exception."""

    def __init__(self, inner: Callable[[InterceptContext], Awaitable[Any]]) -> None:
        self._inner = inner
        self._done: asyncio.Event | None = None
        self._cancelled = False
        self.result: Any = None
        self.exc: BaseException | None = None

    @property
    def called(self) -> bool:
        return self._done is not None

    async def __call__(self, ctx: InterceptContext) -> Any:
        if self._done is None:
            self._done = asyncio.Event()
            try:
                self.result = await self._inner(ctx)
            except asyncio.CancelledError:
                self._cancelled = True  # never memoised: a cancellation belongs to the awaiting task
                raise
            except BaseException as exc:
                self.exc = exc
                raise
            finally:
                self._done.set()
        else:
            await self._done.wait()
        if self._cancelled:
            raise RuntimeError("inner chain cancelled")
        if self.exc is not None:
            raise self.exc
        return self.result


async def run_wraps(
    wraps: Sequence[Interceptor],
    ctx: InterceptContext,
    innermost: Callable[[InterceptContext], Awaitable[Any]],
    *,
    append: Callable[..., Awaitable[Any]],
    blobs: BlobStore,
    accept: Callable[[Any], Any],
    error_of: Callable[[Any], str | None] = lambda _r: None,
    replaced: Callable[[Any, Any], bool] = lambda r, inner: r is not inner,
) -> Any:
    """Nest `wraps` around `innermost` and run the chain for ctx (whose hook is the wrap hook).

    accept(out) turns a wrap's return value into the path's result type (a Substitute's dump into a
    ModelResponse or a ToolOutcome) and raises TypeError for anything else. error_of(result) is the error
    text of an error result (logged as a shadow Deny), else None. replaced(result, inner_result) says whether an
    enforce wrap's result replaces the inner one (inner_result is None when call_next never ran); it is logged as
    an enforce Substitute, except for a POLICY_NEUTRAL wrap: a cache hit must log nothing, or a cached run
    would record events that an uncached replay cannot reproduce (replay equality). Raises WrapFailed when an enforce wrap
    raised from its own code. An enforce wrap's DispatchRefused propagates as a refusal, not a host_error, and nothing
    is logged for it here: a wrap that raises DispatchRefused must already have logged its refusal (as the executor's
    _refuse does, a decision.made by precheck@1, before SnapshotWrap's identity check raises).
    """
    hook = ctx.hook

    def layer(idx: int) -> Callable[[InterceptContext], Awaitable[Any]]:
        if idx == len(wraps):
            return innermost

        async def call(c: InterceptContext) -> Any:
            return await _one(wraps[idx], c, _Once(layer(idx + 1)))

        return call

    async def _one(w: Interceptor, c: InterceptContext, inner: _Once) -> Any:
        start = time.perf_counter()
        applies = getattr(w, "applies_to", None)
        if applies is not None:
            try:
                applied = applies(c)
            except Exception as exc:  # noqa: BLE001 - the wrap's own code: a host_error like a raising around()
                return await _failed(w, c, inner, f"host_error:{type(exc).__name__}", start, exc)
            if not applied:
                return await inner(c)
        shadow = w.mode == "shadow"
        wctx = dataclasses.replace(c, hook=hook, attrs={**c.attrs, "interceptor_mode": w.mode})
        call_next = (lambda _c: inner(c)) if shadow else inner  # shadow: the pipeline's ctx, never the wrap's
        try:
            out = await w.around(wctx, call_next)  # type: ignore[attr-defined]
        except Exception as exc:
            if exc is inner.exc or (isinstance(exc, DispatchRefused) and not shadow):
                raise  # an enforce wrap's DispatchRefused (SnapshotWrap's identity check, D8) is a refusal, not an error
            return await _failed(w, c, inner, f"host_error:{type(exc).__name__}", start, exc)
        try:
            result = accept(out)
        except Exception as exc:  # noqa: BLE001 - a wrong type or an invalid Substitute dump
            return await _failed(w, c, inner, INVALID_RESULT, start, exc)
        if not shadow:
            if w.id not in POLICY_NEUTRAL and replaced(result, inner.result if inner.called else None):
                reason = out.reason if isinstance(out, Substitute) else (error_of(result) or "")
                await _log(w, c, "Substitute", reason, start, None, effective="Substitute")
            return result
        if not (inner.called and inner.exc is None and result is inner.result):
            err = error_of(result) if not isinstance(out, Substitute) else None
            verdict, reason = ("Deny", err) if err is not None else ("Substitute", getattr(out, "reason", ""))
            await _log(w, c, verdict, reason, start, None)
        elif w.id not in POLICY_NEUTRAL:
            await _log(w, c, "Allow", "", start, None)
        return await inner(c)

    async def _failed(
        w: Interceptor, c: InterceptContext, inner: _Once, reason: str, start: float, exc: Exception
    ) -> Any:
        """A wrap's own failure: Deny with a traceback; enforce raises WrapFailed, shadow uses the inner result."""
        tb = "".join(traceback.format_exception(exc))
        await _log(w, c, "Deny", reason, start, tb)
        if w.mode != "shadow":
            raise WrapFailed(reason) from exc
        return await inner(c)

    async def _log(
        w: Interceptor, c: InterceptContext, verdict: str, reason: str, start: float, tb: str | None,
        *, effective: str | None = None,
    ):
        await append(
            kinds.DECISION_MADE,
            {
                "interceptor": f"{w.id}@{w.version}",
                "hook": hook.value,
                "verdict": verdict,
                "reason": reason,
                "latency_ms": int((time.perf_counter() - start) * 1000),
                "mode": w.mode,
                "effective": effective or ("Allow" if w.mode == "shadow" else "Deny"),
                "args_hash": c.tool.args_hash if c.tool else None,
                "tool": c.tool.name if c.tool else None,
                **({"call_id": c.tool.id} if c.tool else {}),
            },
            ctx=c,
            blobs={"traceback": blobs.put(tb.encode("utf-8"))} if tb else None,
        )

    return await layer(0)(ctx)

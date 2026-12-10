"""ReplayWrap: serve recorded model and tool results at the wrap boundary (design 11.1).

Outermost (priority 0) on both gavel.wrap_model and gavel.wrap_tool, and active only when the pipeline's
run_mode is "replay"; otherwise it passes straight through. It returns the recorded result, so the model
adapter and the Dispatcher are never reached.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Hook,
    InterceptContext,
    Kind,
    Substitute,
    ToolOutcome,
)
from gavel.models.base import ModelRefused

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event

DISPATCH_REFUSAL = "dispatch@1"
_ERROR_PREFIX = "error: "


class ReplayDivergence(Exception):
    def __init__(self, step: int, expected: Any, got: Any) -> None:
        super().__init__(f"replay diverged at step {step}: expected {expected!r}, got {got!r}")
        self.step = step
        self.expected = expected
        self.got = got


def _step(step_id: str | None) -> int:
    try:
        return int((step_id or "").rsplit("-", 1)[-1])
    except ValueError:
        return 0


def _is_boundary(e: Event) -> bool:
    """What the Dispatcher recorded for a call that reached it: dispatched, or refused."""
    return e.kind == kinds.TOOL_DISPATCHED or (
        e.kind == kinds.DECISION_MADE and e.payload.get("interceptor") == DISPATCH_REFUSAL
    )


class ReplayWrap:
    id = "replay"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_MODEL, Hook.WRAP_TOOL})
    priority = 0
    mode = "enforce"
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, recorded: Sequence[Event], blobs: BlobStore | None) -> None:
        self._blobs = blobs
        self._hashes = [e.payload["request_hash"] for e in recorded if e.kind == kinds.CONTEXT_RENDERED]
        self._responses = [e.blobs["response"] for e in recorded if e.kind == kinds.MODEL_RESPONSE]
        self._finished = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), None)
        self._boundary = [e for e in recorded if _is_boundary(e)]
        self._results: dict[tuple[str | None, str], list[Event]] = {}
        for e in recorded:
            if e.kind == kinds.TOOL_RESULT:
                self._results.setdefault((e.step_id, e.payload["call_id"]), []).append(e)
        self._rerecord: Callable[..., Awaitable[Event]] | None = None
        self._mk = 0
        self._tk = 0
        self.divergence: ReplayDivergence | None = None

    def bind_rerecord(self, append: Callable[..., Awaitable[Event]]) -> None:
        """The pipeline's append: re-recorded events go through it so observers see them."""
        self._rerecord = append

    def _diverge(self, step: int, expected: Any, got: Any) -> ReplayDivergence:
        # The loop turns exceptions into status "errored"; replay_exact re-raises the FIRST divergence.
        div = ReplayDivergence(step, expected, got)
        if self.divergence is None:
            self.divergence = div
        return div

    async def around(
        self, ctx: InterceptContext, call_next: Callable[[InterceptContext], Awaitable[Any]]
    ) -> Any:
        if ctx.attrs.get("run_mode") != "replay":
            return await call_next(ctx)
        if ctx.hook == Hook.WRAP_MODEL:
            return self._model(ctx)
        return await self._tool(ctx)

    # --- model ----------------------------------------------------------------------------

    def _model(self, ctx: InterceptContext) -> Substitute:
        k = self._mk
        self._mk += 1
        got = sha256_hex(ctx.model_request)  # == request_hash(req): the request's JSON dump
        if k >= len(self._hashes) or got != self._hashes[k]:
            expected = self._hashes[k] if k < len(self._hashes) else "no recorded request"
            raise self._diverge(k + 1, expected, got)
        if k >= len(self._responses):
            self._reproduce_outcome(k, got)
        assert self._blobs is not None
        return Substitute(result=self._blobs.get_json(self._responses[k]), reason="replay")

    def _reproduce_outcome(self, k: int, got: str) -> None:
        """The recorded run ended inside this model call: raise what the live call raised (R17)."""
        fin = self._finished or {}
        status = fin.get("status")
        if fin.get("steps") == k + 1:
            if status == "interrupted":
                raise KeyboardInterrupt
            if status == "refused":
                raise ModelRefused("recorded refusal")
            if status == "errored" and isinstance(fin.get("error"), str):
                name, _, msg = fin["error"].partition(": ")
                raise type(name, (Exception,), {})(msg)
        raise self._diverge(k + 1, "no recorded response", got)

    # --- tool -----------------------------------------------------------------------------

    async def _tool(self, ctx: InterceptContext) -> Substitute | ToolOutcome:
        call = ctx.tool
        assert call is not None
        step = _step(ctx.step_id)
        k = self._tk
        self._tk += 1
        got = (ctx.step_id, call.name, call.args_hash)
        if k >= len(self._boundary):
            raise self._diverge(step, "no recorded dispatch", got)
        b = self._boundary[k]
        expected = (b.step_id, b.payload.get("tool", call.name), b.payload["args_hash"])
        pending = self._results.get((ctx.step_id, call.id))
        if got != expected or not pending:
            raise self._diverge(step, expected, got)
        result = pending.pop(0)
        # Re-record what the Dispatcher recorded (tool.dispatched, or its refusal), so the streams match.
        if self._rerecord is not None:
            await self._rerecord(
                b.kind,
                b.payload,
                actor=b.actor,
                on_behalf_of=ctx.on_behalf_of,
                step_id=b.step_id,
                approval_id=b.approval_id,
                mode="replay",
                blobs=b.blobs,
            )
        return self._outcome(step, result.payload["text"], result.payload["is_error"])

    def _outcome(self, step: int, text: str, is_error: bool) -> Substitute | ToolOutcome:
        """A wrap result the pipeline turns back into exactly the recorded ToolResult text and is_error."""
        if is_error:
            if not text.startswith(_ERROR_PREFIX) or len(text) == len(_ERROR_PREFIX):
                raise self._diverge(step, "a reproducible tool error", text)
            return ToolOutcome(status="error", error=text[len(_ERROR_PREFIX):])
        try:
            result = json.loads(text)
        except ValueError:
            raise self._diverge(step, "a JSON tool result", text) from None
        if json.dumps(result, ensure_ascii=False) != text:
            raise self._diverge(step, text, json.dumps(result, ensure_ascii=False))
        return Substitute(result=result, reason="replay")

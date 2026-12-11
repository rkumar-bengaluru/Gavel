"""ReplayWrap: serve recorded model and tool results at the wrap boundary (design 11.1).

Outermost (priority 0) on both gavel.wrap_model and gavel.wrap_tool, and active only when the pipeline's
run_mode is "replay"; otherwise it passes straight through. It returns the recorded result, so the model
adapter and the Dispatcher are never reached.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    DispatchRefused,
    Hook,
    InterceptContext,
    Kind,
    ReplayDivergence,
    Substitute,
    ToolOutcome,
    TransportResult,
)
from gavel.models.base import ModelRefused

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event

__all__ = ["DISPATCH_REFUSAL", "HARNESS_READ", "ReplayDivergence", "ReplayWrap"]

DISPATCH_REFUSAL = "dispatch@1"
HARNESS_READ = "harness_read"


def _step(step_id: str | None) -> int:
    try:
        return int((step_id or "").rsplit("-", 1)[-1])
    except ValueError:
        return 0


def _is_boundary(e: Event) -> bool:
    """What the Dispatcher recorded for a model's call that reached it: dispatched, or refused. A harness
    read is not one: it never passes through the wraps."""
    if e.payload.get("purpose") == HARNESS_READ:
        return False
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
            if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose") != HARNESS_READ:  # no call_id (C14)
                self._results.setdefault((e.step_id, e.payload["call_id"]), []).append(e)
        self._rerecord: Callable[..., Awaitable[Event]] | None = None
        self._note_dispatch: Callable[[str | None, str, int, TransportResult], None] | None = None
        self._mk = 0
        self._tk = 0
        self.divergence: ReplayDivergence | None = None

    def bind_rerecord(
        self,
        append: Callable[..., Awaitable[Event]],
        note_dispatch: Callable[[str | None, str, int, TransportResult], None] | None = None,
    ) -> None:
        """The pipeline's append (re-recorded events go through it so observers see them), and its record of
        what the innermost layer produced: ReplayWrap stands in for the Dispatcher."""
        self._rerecord = append
        self._note_dispatch = note_dispatch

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

    async def _tool(self, ctx: InterceptContext) -> ToolOutcome:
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
        result_event = pending.pop(0)
        result = result_event.payload
        rerecorded: Event | None = None
        # Re-record what the Dispatcher recorded (tool.dispatched, or its refusal), so the streams match.
        if self._rerecord is not None:
            rerecorded = await self._rerecord(
                b.kind,
                b.payload,
                actor=b.actor,
                on_behalf_of=ctx.on_behalf_of,
                step_id=b.step_id,
                approval_id=b.approval_id,
                mode="replay",
                blobs=b.blobs,
            )
        if b.kind == kinds.DECISION_MADE:
            # A recorded refusal: raise what the Dispatcher raised, so the pipeline builds the live result (C8).
            raise DispatchRefused(str(b.payload.get("reason", "")))
        origin = result.get("origin", "dispatched")  # recorded before origin existed: the server answered
        seq = rerecorded.seq if rerecorded is not None else None
        # Live kept the dispatched_seq iff the result hangs off this tool.dispatched (always when dispatched).
        keep = seq is not None and (origin == "dispatched" or result_event.parent_seq == b.seq)
        # What the server answered, when the model was shown something else: the pipeline writes it back (C21).
        rt = result.get("transport")
        inner = TransportResult(rt["text"], rt["is_error"], {}, rt["outcome"]) if isinstance(rt, dict) else None
        if "transport_outcome" in result and result["transport_outcome"] is None:
            # A wrap answered with no transport result: rebuild that outcome so the text and null match.
            outcome = self._bare(step, result["text"], result["is_error"])
            if inner is not None and seq is not None and self._note_dispatch is not None:
                self._note_dispatch(ctx.step_id, call.id, seq, inner)
        else:  # the recorded text, byte for byte
            served = TransportResult(
                result["text"], result["is_error"], {}, result.get("transport_outcome", "returned")
            )
            if seq is not None and self._note_dispatch is not None:
                self._note_dispatch(ctx.step_id, call.id, seq, inner if inner is not None else served)
            # A substituted result: an equal but distinct object, as a wrap's own result was live.
            outcome = ToolOutcome(
                status="unknown", transport=served if origin == "dispatched" else dataclasses.replace(served)
            )
        return dataclasses.replace(outcome, dispatched_seq=seq if keep else None)

    def _bare(self, step: int, text: str, is_error: bool) -> ToolOutcome:
        """A wrap outcome without a transport result that the pipeline turns back into exactly `text`."""
        if is_error and text.startswith("error: ") and len(text) > len("error: "):
            return ToolOutcome(status="error", error=text[len("error: "):])
        if not is_error:
            try:
                raw = json.loads(text)
            except ValueError:
                raw = None
            if raw is not None and json.dumps(raw, ensure_ascii=False) == text:
                return ToolOutcome(status="unknown", raw_result=raw)
        raise self._diverge(step, "a reproducible wrap result", text)

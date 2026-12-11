"""Replay's model side and recorded clocks (design 11.1, D8, D9): the adapter is cut innermost too.

RecordedAdapter stands where the provider adapter stands, so every wrap_model wrap (shadow ones included)
runs in replay as it did live. recorded_token_clocks serves the approval-token clock readings the live run
logged, so token minting and the Dispatcher's expiry check decide in replay as they decided live.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.intercept.contract import ReplayDivergence
from gavel.models.base import ModelRefused, ModelRequest, ModelResponse, request_hash

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event
    from gavel.models.profiles import ModelProfile

__all__ = ["RecordedAdapter", "recorded_token_clocks"]

TOKEN_TTL_S = 300  # approvals._mint_token: expires_at = clock() + 300


class RecordedAdapter:
    """A ModelAdapter that serves the k-th recorded model.response to the k-th request, after checking the
    request's hash against the k-th context.rendered. Past the recorded responses it re-raises how the live
    run ended inside that call (interrupted, refused or errored, R17); anything else is a ReplayDivergence.
    The first divergence is kept in `divergence` (the loop turns the exception into status errored)."""

    def __init__(self, recorded: Sequence[Event], blobs: BlobStore, profile: ModelProfile) -> None:
        self.profile = profile
        self._blobs = blobs
        self._hashes = [e.payload["request_hash"] for e in recorded if e.kind == kinds.CONTEXT_RENDERED]
        self._responses = [e.blobs["response"] for e in recorded if e.kind == kinds.MODEL_RESPONSE]
        self._finished = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), None)
        self._k = 0
        self.divergence: ReplayDivergence | None = None

    def build_payload(self, req: ModelRequest) -> dict:
        raise RuntimeError("replay builds no provider payload")

    def _diverge(self, step: int, expected: object, got: object) -> ReplayDivergence:
        div = ReplayDivergence(step, expected, got)
        if self.divergence is None:
            self.divergence = div
        return div

    async def complete(self, req: ModelRequest) -> ModelResponse:
        k = self._k
        self._k += 1
        got = request_hash(req)
        if k >= len(self._hashes) or got != self._hashes[k]:
            expected = self._hashes[k] if k < len(self._hashes) else "no recorded request"
            raise self._diverge(k + 1, expected, got)
        if k >= len(self._responses):
            self._reproduce_outcome(k, got)
        return ModelResponse.model_validate(self._blobs.get_json(self._responses[k]))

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


def recorded_token_clocks(recorded: Sequence[Event]) -> tuple[Callable[[], float], Callable[[], float]]:
    """(mint clock, check clock): the mint clock serves each recorded approval.resolved token's
    expires_at - 300, the check clock each recorded token_checked_at (tool.dispatched or a dispatch@1
    refusal), in log order. Either raises ReplayDivergence once exhausted (replay read a clock the live run
    did not)."""
    mints = [
        float(e.payload["token"]["expires_at"]) - TOKEN_TTL_S
        for e in recorded
        if e.kind == kinds.APPROVAL_RESOLVED and isinstance(e.payload.get("token"), dict)
    ]
    checks = [
        float(e.payload["token_checked_at"])
        for e in recorded
        if e.kind in (kinds.TOOL_DISPATCHED, kinds.DECISION_MADE) and "token_checked_at" in e.payload
    ]

    def serve(readings: list[float], what: str) -> Callable[[], float]:
        it = iter(readings)

        def clock() -> float:
            try:
                return next(it)
            except StopIteration:
                raise ReplayDivergence(0, f"a recorded {what} reading", "no more recorded readings") from None

        return clock

    return serve(mints, "token mint clock"), serve(checks, "token check clock")

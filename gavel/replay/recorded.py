"""Replay's model side and recorded clocks (design 11.1, D8, D9): the adapter is cut innermost too.

RecordedAdapter stands where the provider adapter stands, so every wrap_model wrap (shadow ones included)
runs in replay as it did live. recorded_token_clocks serves the approval-token clock readings the live run
logged, so token minting and the Dispatcher's expiry check decide in replay as they decided live.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.intercept.contract import ReplayDivergence
from gavel.models.base import ModelRefused, ModelRequest, ModelResponse, request_hash

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event
    from gavel.models.profiles import ModelProfile

__all__ = ["RecordedAdapter", "RecordedClock", "recorded_token_clocks"]

TOKEN_TTL_S = 300  # approvals._mint_token: expires_at = clock() + 300


class RecordedAdapter:
    """A ModelAdapter that serves the k-th recorded model.response to the k-th request, after checking the
    request's hash against the k-th context.rendered. Past the recorded responses it re-raises how the live
    run ended inside that call (interrupted, refused or errored, R17); anything else is a ReplayDivergence.
    The first divergence is kept in `divergence` (the loop turns the exception into status errored)."""

    def __init__(self, recorded: Sequence[Event], blobs: BlobStore, profile: ModelProfile) -> None:
        self.profile = profile
        self._blobs = blobs
        # A malformed entry is kept as None and diverges when it is reached (never a KeyError at build time).
        self._hashes = [_str(e.payload.get("request_hash")) for e in recorded if e.kind == kinds.CONTEXT_RENDERED]
        self._responses = [_str(e.blobs.get("response")) for e in recorded if e.kind == kinds.MODEL_RESPONSE]
        self._finished = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), None)
        self._k = 0
        self.divergence: ReplayDivergence | None = None

    def build_payload(self, req: ModelRequest) -> dict:
        raise RuntimeError("replay builds no provider payload")

    def _diverge(self, step: int, expected: object, got: object) -> ReplayDivergence:
        div = ReplayDivergence(step, expected, got, at="model call")
        if self.divergence is None:
            self.divergence = div
        return div

    async def complete(self, req: ModelRequest) -> ModelResponse:
        k = self._k
        self._k += 1
        got = request_hash(req)
        if k >= len(self._hashes) or got != self._hashes[k]:
            expected = "no recorded request" if k >= len(self._hashes) else self._hashes[k] or "a recorded request_hash"
            raise self._diverge(k + 1, expected, got)
        if k >= len(self._responses):
            self._reproduce_outcome(k, got)
        blob = self._responses[k]
        try:
            if blob is None:
                raise ValueError("no response blob")
            return ModelResponse.model_validate(self._blobs.get_json(blob))
        except Exception as exc:  # a missing or malformed recorded response
            raise self._diverge(k + 1, "a well-formed recorded response", f"{type(exc).__name__}: {exc}") from exc

    def _reproduce_outcome(self, k: int, got: str) -> None:
        """The recorded run ended inside this model call: raise what the live call raised (R17). That is the call of
        the last recorded context.rendered, which has no recorded model.response: a step may make several calls, so
        the step count does not say which call it was (M6 F6)."""
        fin = self._finished or {}
        status = fin.get("status")
        if k == len(self._hashes) - 1:
            if status == "interrupted":
                raise KeyboardInterrupt
            if status == "refused":
                raise ModelRefused("recorded refusal")
            if status == "errored" and isinstance(fin.get("error"), str):
                name, _, msg = fin["error"].partition(": ")
                raise type(name, (Exception,), {})(msg)
        raise self._diverge(k + 1, "no recorded response", got)


def _str(v: object) -> str | None:
    return v if isinstance(v, str) else None


def _reading(v: object) -> float | None:
    """A recorded clock reading: a finite int or float (bool is not one), else None (malformed)."""
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return float(v)


def _mint_reading(expires_at: float) -> float:
    """The mint reading for a recorded expires_at: minting adds TOKEN_TTL_S back. For any expires_at >= 300
    (every real clock) the difference round-trips exactly, so the replayed token carries the recorded
    expires_at itself; below 300 no reading can mint it, and compare_events ignores expires_at anyway."""
    return expires_at - TOKEN_TTL_S


class RecordedClock:
    """Serves recorded readings in log order. Exhausted, or at a malformed reading, it raises ReplayDivergence
    (replay read a clock the live run did not, or cannot serve it); the first is kept in `divergence`."""

    def __init__(self, readings: Sequence[float | None], what: str) -> None:
        self._readings = list(readings)
        self._what = what
        self._n = 0
        self.divergence: ReplayDivergence | None = None

    def __call__(self) -> float:
        n = self._n
        self._n += 1
        value = self._readings[n] if n < len(self._readings) else None
        if value is None:
            got = "no more recorded readings" if n >= len(self._readings) else "a malformed recorded reading"
            div = ReplayDivergence(0, f"a recorded {self._what} reading (#{n + 1})", got)
            if self.divergence is None:
                self.divergence = div
            raise div
        return value


def recorded_token_clocks(recorded: Sequence[Event]) -> tuple[RecordedClock, RecordedClock]:
    """(mint clock, check clock): the mint clock serves, for each recorded approval.resolved token, the reading
    that mints exactly its recorded expires_at (expires_at - 300, D9); the check clock each recorded
    token_checked_at (tool.dispatched or a dispatch@1 refusal), in log order. See RecordedClock."""
    mints: list[float | None] = []
    for e in recorded:
        if e.kind == kinds.APPROVAL_RESOLVED and "token" in e.payload:
            token = e.payload["token"]
            at = _reading(token.get("expires_at")) if isinstance(token, dict) else None
            mints.append(_mint_reading(at) if at is not None else None)
    checks = [
        _reading(e.payload["token_checked_at"])
        for e in recorded
        if e.kind in (kinds.TOOL_DISPATCHED, kinds.DECISION_MADE) and "token_checked_at" in e.payload
    ]
    return RecordedClock(mints, "token mint clock"), RecordedClock(checks, "token check clock")

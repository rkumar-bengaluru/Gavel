"""Exact replay: re-run the loop on recorded model/tool outputs and compare event streams."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets
from gavel.core.canon import sha256_hex
from gavel.core.events import Event, EventLog, read_events
from gavel.core.loop import run
from gavel.core.ports import ToolResult
from gavel.core.ulid import new_ulid
from gavel.models.base import ModelRefused, ModelRequest, ModelResponse, ToolCallReq, ToolSpec, request_hash
from gavel.models.profiles import load_profile, profile_hash
from gavel.tools import TOOLS


class ReplayDivergence(Exception):
    def __init__(self, step: int, expected: Any, got: Any) -> None:
        super().__init__(f"replay diverged at step {step}: expected {expected!r}, got {got!r}")
        self.step = step
        self.expected = expected
        self.got = got


@dataclass(frozen=True)
class FidelityReport:
    equal: bool
    first_diff: dict | None
    events: int


class ReplayModelCaller:
    def __init__(self, recorded: Sequence[Event], blobs: BlobStore) -> None:
        self._hashes = [e.payload["request_hash"] for e in recorded if e.kind == kinds.CONTEXT_RENDERED]
        self._responses = [e.blobs["response"] for e in recorded if e.kind == kinds.MODEL_RESPONSE]
        self._blobs = blobs
        self._k = 0
        self._finished = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), None)
        self.divergence: ReplayDivergence | None = None

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse:
        k = self._k
        self._k += 1
        got = request_hash(req)
        if k >= len(self._hashes) or got != self._hashes[k]:
            expected = self._hashes[k] if k < len(self._hashes) else "no recorded request"
            self.divergence = ReplayDivergence(k + 1, expected, got)
            raise self.divergence
        if k >= len(self._responses):
            self._reproduce_outcome(k, got)
        return ModelResponse.model_validate(self._blobs.get_json(self._responses[k]))


    def _reproduce_outcome(self, k: int, got: str) -> None:
        """The recorded run ended inside this model call: raise what the live call raised."""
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
        self.divergence = ReplayDivergence(k + 1, "no recorded response", got)
        raise self.divergence


class ReplayToolRunner:
    def __init__(self, recorded: Sequence[Event], specs: Sequence[ToolSpec]) -> None:
        self.specs = tuple(specs)
        self._proposed = [e for e in recorded if e.kind == kinds.TOOL_PROPOSED]
        self._results = {e.parent_seq: e for e in recorded if e.kind == kinds.TOOL_RESULT}
        self._k = 0
        self.divergence: ReplayDivergence | None = None

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]:
        out: list[ToolResult] = []
        for c in calls:
            k = self._k
            self._k += 1
            step = int(step_id.rsplit("-", 1)[-1])
            got = (c.name, sha256_hex(c.args) if c.args is not None else None)
            if k >= len(self._proposed):
                self.divergence = ReplayDivergence(step, "no recorded tool call", got)
                raise self.divergence
            p = self._proposed[k]
            expected = (p.payload["name"], p.payload["args_hash"])
            res = self._results.get(p.seq)
            if got != expected or res is None:
                self.divergence = ReplayDivergence(step, expected, got)
                raise self.divergence
            out.append(
                ToolResult(
                    call_id=res.payload["call_id"],
                    name=res.payload["name"],
                    text=res.payload["text"],
                    is_error=res.payload["is_error"],
                )
            )
        return out


_ENVELOPE_IGNORED = {"ts", "run_id", "hash", "prev_hash", "mode"}
_FINGERPRINT_IGNORED = {"git_sha", "git_dirty", "fingerprint_hash"}


def _comparable(e: Event) -> dict[str, Any]:
    d = {k: v for k, v in e.to_dict().items() if k not in _ENVELOPE_IGNORED}
    payload = dict(d["payload"])
    if e.kind == kinds.RUN_STARTED and isinstance(payload.get("fingerprint"), dict):
        payload["fingerprint"] = {
            k: v for k, v in payload["fingerprint"].items() if k not in _FINGERPRINT_IGNORED
        }
    if e.kind == kinds.BUDGET_TICK:
        payload.pop("elapsed_ms", None)
    d["payload"] = payload
    return d


def compare_events(recorded: Sequence[Event], replayed: Sequence[Event]) -> FidelityReport:
    for a, b in zip(recorded, replayed, strict=False):
        da, db = _comparable(a), _comparable(b)
        for field in da:
            if da[field] != db[field]:
                diff = {"seq": a.seq, "field": field, "recorded": da[field], "replayed": db[field]}
                return FidelityReport(False, diff, len(recorded))
    if len(recorded) != len(replayed):
        diff = {"seq": min(len(recorded), len(replayed)), "field": "event_count",
                "recorded": len(recorded), "replayed": len(replayed)}
        return FidelityReport(False, diff, len(recorded))
    return FidelityReport(True, None, len(recorded))


def replay_exact(run_dir: Path, out_dir: Path) -> FidelityReport:
    run_dir = Path(run_dir)
    recorded, warning = read_events(run_dir / "events.jsonl")
    if not recorded:
        raise ReplayDivergence(0, "a readable event log", warning)
    started = next(e for e in recorded if e.kind == kinds.RUN_STARTED)
    fp = started.payload["fingerprint"]
    task = next(e for e in recorded if e.kind == kinds.INPUT_RECEIVED).payload["text"]
    fin = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), {})
    if fin.get("reason") == "budget:wall":
        raise ReplayDivergence(0, "replayable run", "budget:wall run is not exactly replayable")
    profile = load_profile(fp["profile_name"])
    if profile_hash(profile) != fp["profile_hash"]:
        raise ReplayDivergence(0, fp["profile_hash"], profile_hash(profile))

    log = EventLog.create(Path(out_dir), run_id=new_ulid())
    model = ReplayModelCaller(recorded, BlobStore(run_dir / "blobs"))
    tools = ReplayToolRunner(recorded, [spec for spec, _ in TOOLS.values()])
    try:
        asyncio.run(
            run(
                task,
                profile=profile,
                model=model,
                tools=tools,
                log=log,
                principal=recorded[0].on_behalf_of,
                budgets=Budgets(tokens=profile.token_budget, wall_s=float("inf")),
                extra_fingerprint={"profile_name": fp["profile_name"]},
                mode="replay",
            )
        )
    finally:
        log.close()
    if model.divergence or tools.divergence:
        raise (model.divergence or tools.divergence)
    return compare_events(recorded, log.events)

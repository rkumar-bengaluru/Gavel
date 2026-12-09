"""Exact replay: re-run the loop on recorded model/tool outputs and compare event streams."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.approval.port import ApprovalDecision
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import Event, EventLog, read_events
from gavel.core.loop import run
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.replay import ReplayDivergence, ReplayWrap
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import ApprovalCard, Interceptor, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile, profile_hash
from gavel.tools import MANIFESTS, TOOLS

__all__ = ["FidelityReport", "ReplayApprovalPort", "ReplayDivergence", "compare_events", "replay_exact"]


@dataclass(frozen=True)
class FidelityReport:
    equal: bool
    first_diff: dict | None
    events: int


class ReplayApprovalPort:
    """Serves the recorded human decisions in order (approval.resolved), and the recorded approval ids.

    Out of recorded decisions it rejects. A recorded port error is re-raised under the same type name.
    """

    def __init__(self, recorded: Sequence[Event]) -> None:
        self._ids = [e.payload["approval_id"] for e in recorded if e.kind == kinds.APPROVAL_REQUESTED]
        self._decisions = [e.payload for e in recorded if e.kind == kinds.APPROVAL_RESOLVED]

    def next_id(self) -> str:
        return self._ids.pop(0) if self._ids else new_ulid()

    async def request(self, card: ApprovalCard) -> ApprovalDecision:
        if not self._decisions:
            return ApprovalDecision("reject", "replay")
        d = self._decisions.pop(0)
        if d["action"] == "error":
            raise type(str(d.get("error", "ApprovalError")), (Exception,), {})("recorded approval error")
        return ApprovalDecision(d["action"], d["approver"], d.get("edited_args"))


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
    if e.kind in (kinds.DECISION_MADE, kinds.APPROVAL_RESOLVED):
        payload.pop("latency_ms", None)
    if e.kind == kinds.APPROVAL_RESOLVED and isinstance(payload.get("token"), dict):
        # expires_at reads the clock; run_id is the replay log's own id (the envelope run_id is ignored too).
        payload["token"] = {k: v for k, v in payload["token"].items() if k not in ("expires_at", "run_id")}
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


def replay_exact(run_dir: Path, out_dir: Path, *, extra_interceptors: Sequence[Interceptor] = ()) -> FidelityReport:
    """Replay through the default `gavel run` pipeline; extra_interceptors adds any the run was recorded with."""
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
    budgets = Budgets(tokens=profile.token_budget, wall_s=float("inf"))
    state = BudgetState()
    specs = [spec for spec, _ in TOOLS.values()]
    wrap = ReplayWrap(recorded, BlobStore(run_dir / "blobs"))
    approvals = ReplayApprovalPort(recorded)
    principal = recorded[0].on_behalf_of
    # The default `gavel run` pipeline plus ReplayWrap outermost. No adapter: a model call that reached the
    # innermost layer would raise. The tool functions are registered but never reached (ReplayWrap substitutes).
    pipeline = Pipeline(
        [*required_interceptors(MANIFESTS, specs, budgets, state), *extra_interceptors, wrap],
        log,
        Principal(user=principal, host="replay", elevation="standard", session_id=log.run_id),
        approvals,
        "replay",
        clock=lambda: 0.0,  # approval tokens never expire in replay
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        manifests=MANIFESTS,
        specs=specs,
        adapter=None,
        id_source=approvals.next_id,
    )
    try:
        asyncio.run(
            run(
                task,
                profile=profile,
                model=pipeline,
                tools=pipeline,
                log=log,
                principal=principal,
                budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": fp["profile_name"]},
                mode="replay",
            )
        )
    finally:
        log.close()
    if wrap.divergence:
        raise wrap.divergence
    return compare_events(recorded, log.events)

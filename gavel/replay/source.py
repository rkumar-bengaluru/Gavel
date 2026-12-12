"""The replay source and run, shared by exact and cut-point replay (M3c Task 5).

prepare() makes every refusal replay makes before anything runs; run_replay() re-runs the recorded pipeline, cut
at the model adapter and the transport, over a registry the caller builds (the shipped policy for exact replay, a
policy bundle for cut-point replay). Imports nothing from gavel.mcp (import contract 1).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.approval.port import ApprovalDecision
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import Event, EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.core.render import RENDER_POLICY
from gavel.core.ulid import new_ulid
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import ApprovalCard, Interceptor, Principal, ReplayDivergence
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import ModelProfile, load_profile, profile_hash
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools.registry import ToolRegistry
from gavel.tools.servers import IMPLS, ServerSpec

__all__ = ["ENVELOPE_IGNORED", "ReplayApprovalPort", "ReplayRefused", "Replayed", "Source", "comparable", "prepare", "run_replay"]


class ReplayRefused(Exception):
    """The source run cannot be replayed: a broken chain (design 3.2) or a malformed run."""


class ReplayApprovalPort:
    """Serves the recorded human decisions in order (approval.resolved), and the recorded approval ids.

    Out of recorded decisions it rejects. A recorded port error is re-raised under the same type name. A recording
    whose approval events lack an approval id, an action or an approver is refused at construction (ReplayRefused).
    """

    def __init__(self, recorded: Sequence[Event]) -> None:
        self._ids: list[str] = []
        self._decisions: list[dict] = []
        for e in recorded:
            if e.kind == kinds.APPROVAL_REQUESTED:
                if not isinstance(e.payload.get("approval_id"), str):
                    raise ReplayRefused(f"malformed run: approval.requested at seq {e.seq} has no approval_id")
                self._ids.append(e.payload["approval_id"])
            elif e.kind == kinds.APPROVAL_RESOLVED:
                if not all(isinstance(e.payload.get(k), str) for k in ("approval_id", "action", "approver")):
                    raise ReplayRefused(
                        f"malformed run: approval.resolved at seq {e.seq} lacks approval_id, action or approver")
                self._decisions.append(e.payload)

    def next_id(self) -> str:
        return self._ids.pop(0) if self._ids else new_ulid()

    async def request(self, card: ApprovalCard) -> ApprovalDecision:
        if not self._decisions:
            return ApprovalDecision("reject", "replay")
        d = self._decisions.pop(0)
        if d["action"] == "error":
            raise type(str(d.get("error", "ApprovalError")), (Exception,), {})("recorded approval error")
        return ApprovalDecision(d["action"], d["approver"], d.get("edited_args"))


@dataclass(frozen=True)
class Source:
    """A recorded run that passed every refusal. The caller builds `local_registry(servers, policy=...)` and,
    when toy_on is False, removes the toy definitions."""

    run_dir: Path
    recorded: list[Event]
    warning: str | None  # set when the source log was truncated and only its valid prefix replays
    fingerprint: dict
    config: dict
    task: str
    profile_name: str
    profile: ModelProfile
    servers: list[ServerSpec]
    toy_on: bool


@dataclass(frozen=True)
class Replayed:
    events: list[Event]
    divergence: ReplayDivergence | None  # the first boundary the recording could not serve, in exact replay's order


ENVELOPE_IGNORED = {"ts", "run_id", "hash", "prev_hash", "mode"}


def comparable(e: Event) -> dict[str, Any]:
    """An event as exact replay compares it: no timestamps, ids, hashes, clock readings or tracebacks."""
    d = {k: v for k, v in e.to_dict().items() if k not in ENVELOPE_IGNORED}
    payload = dict(d["payload"])
    if e.kind == kinds.RUN_STARTED and isinstance(payload.get("fingerprint"), dict):
        # Config only: where the run happened (environment) is noted, never compared.
        payload["fingerprint"] = {
            k: v for k, v in payload["fingerprint"].items() if k not in ("environment", "fingerprint_hash")
        }
    if e.kind == kinds.BUDGET_TICK:
        payload.pop("elapsed_ms", None)
    if e.kind in (kinds.DECISION_MADE, kinds.APPROVAL_RESOLVED):
        payload.pop("latency_ms", None)
    if e.kind == kinds.APPROVAL_RESOLVED and isinstance(payload.get("token"), dict):
        # expires_at reads the clock; run_id is the replay log's own id (the envelope run_id is ignored too).
        payload["token"] = {k: v for k, v in payload["token"].items() if k not in ("expires_at", "run_id")}
    d["payload"] = payload
    if "traceback" in d["blobs"]:  # names source lines and paths: logged, never compared
        d["blobs"] = {k: v for k, v in d["blobs"].items() if k != "traceback"}
    return d


def _source(run_dir: Path) -> tuple[list[Event], str | None]:
    """The recorded events, refusing a broken chain (design 3.2). A truncated log (a crashed run) replays
    its valid prefix with a warning, so it stays inspectable (4.7)."""
    report = verify_log(run_dir / "events.jsonl")
    if report.status == "broken":
        raise ReplayRefused(f"source log broken at seq {report.first_bad_seq}: {report.reason}")
    recorded, _ = read_events(run_dir / "events.jsonl")
    if not recorded:
        raise ReplayRefused(f"source log has no events: {report.reason or 'empty'}")
    if report.status == "intact":
        return recorded, None
    return recorded, f"source log truncated after {len(recorded)} events: {report.reason}"


def first_event(recorded: Sequence[Event], kind: str) -> Event:
    ev = next((e for e in recorded if e.kind == kind), None)
    if ev is None:
        raise ReplayRefused(f"malformed run: no {kind} event")
    return ev


def _field(payload: Any, key: str, where: str, typ: type = str) -> Any:
    val = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(val, typ):
        raise ReplayRefused(f"malformed run: {where} has no {key}")
    return val


def _servers(config: dict) -> list[ServerSpec]:
    """The recorded servers, rebuilt from the fingerprint's config.port.servers for the fingerprint comparison
    only (rulings C18): nothing is launched in replay. The scenario itself is not recorded (only its hash), so
    no factory is called; the spec's fingerprint() equals the recorded entry by construction."""
    port = config.get("port")
    rows = port.get("servers", []) if isinstance(port, dict) else []
    if not isinstance(rows, list):
        raise ReplayRefused("malformed run: config.port.servers is not a list")
    out = []
    for row in rows:
        impl = _field(row, "impl", "a recorded server")
        name = _field(row, "name", "a recorded server")
        if impl not in IMPLS:
            raise ReplayRefused(f"unknown server impl {impl!r}")
        if IMPLS[impl][0] != name:
            raise ReplayRefused(f"server {name!r} is not served by impl {impl!r}")
        launch = _field(row, "launch", "a recorded server", dict)
        commit = row.get("commit")
        if commit is not None and not isinstance(commit, str):
            raise ReplayRefused("malformed run: a recorded server has no commit")
        out.append(ServerSpec(
            name=name, impl=impl, executable=sys.executable, argv=(), package=_field(row, "package", "a recorded server"),
            commit=commit, launch=tuple(sorted(launch.items())),
        ))
    return out


def prepare(run_dir: Path) -> Source:
    """Every refusal replay makes before it runs: ReplayRefused for a broken or malformed source run (or one
    recorded before the fingerprint v2, M3b or render policy v2), ReplayDivergence for a budget:wall run or a
    profile whose hash differs from the recorded one."""
    run_dir = Path(run_dir)
    recorded, warning = _source(run_dir)
    if recorded[0].run_id != run_dir.name:
        raise ReplayRefused(
            f"run folder {run_dir.name!r} does not match the log's run_id {recorded[0].run_id!r}"
        )
    fp = _field(first_event(recorded, kinds.RUN_STARTED).payload, "fingerprint", "run.started", dict)
    task = _field(first_event(recorded, kinds.INPUT_RECEIVED).payload, "text", "input.received")
    if fp.get("v", 1) != 2:  # a v1 fingerprint has no "v"
        raise ReplayRefused(f"recorded with fingerprint v{fp.get('v', 1)}; re-record the run")
    if any(
        e.kind == kinds.TOOL_DISPATCHED and e.payload.get("purpose", "model_call") == "model_call"
        and "call_id" not in e.payload
        for e in recorded
    ):  # D9: the transport serves a substituted result by its call_id
        raise ReplayRefused("recorded before M3b (tool.dispatched has no call_id); re-record the run")
    fin = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), {})
    if fin.get("reason") == "budget:wall":
        raise ReplayDivergence(0, "replayable run", "budget:wall run is not exactly replayable")
    config = _field(fp, "config", "the fingerprint", dict)
    if config.get("render_policy") != RENDER_POLICY:  # plan C5: v2 logs more facts and renders notes
        raise ReplayRefused(
            f"recorded with render policy {config.get('render_policy')} (before M3c); re-record the run")
    profile_name = _field(config, "profile_name", "the fingerprint")
    try:
        profile = load_profile(profile_name)
    except Exception as exc:  # any unreadable profile refuses the replay
        raise ReplayRefused(f"cannot load profile {profile_name!r}: {type(exc).__name__}: {exc}") from exc
    recorded_hash = _field(config, "profile_hash", "the fingerprint")
    if profile_hash(profile) != recorded_hash:
        raise ReplayDivergence(0, recorded_hash, profile_hash(profile))
    servers = _servers(config)
    toy_on = config.get("toy", True)  # a launch fact (gavel run: off under --impl winsim unless --toy)
    if not isinstance(toy_on, bool):
        raise ReplayRefused("malformed run: the fingerprint's toy is not a boolean")
    port = config.get("port")
    if not isinstance(port, dict) or "executor" not in port:  # recorded before M3b Task 10; malformed: divergence
        raise ReplayRefused("recorded without config.port.executor (before M3b); re-record the run")
    return Source(run_dir, recorded, warning, fp, config, task, profile_name, profile, servers, toy_on)


def run_replay(
    src: Source,
    out_dir: Path,
    registry: ToolRegistry,
    *,
    run_id: str | None,
    extra_interceptors: Sequence[Interceptor] = (),
    executor_factory: Callable[[ToolRegistry, Sequence[Event]], ReplayChangeExecutor] = ReplayChangeExecutor,
) -> Replayed:
    """Re-run the recorded loop through the default `gavel run` pipeline over `registry`, in mode "replay"; the
    replay log is out_dir (named run_id). Returns its events and the first divergence a boundary reported."""
    recorded = src.recorded
    # The executor's logic on the recorded clock, with the recorded authority (D7); the in-process one would
    # settle on MonotonicClock and really sleep (C12).
    executor = executor_factory(registry, recorded)
    log = EventLog.create(Path(out_dir), run_id=run_id or new_ulid())
    budgets = Budgets(tokens=src.profile.token_budget, wall_s=float("inf"))
    state = BudgetState()
    recorded_blobs = BlobStore(src.run_dir / "blobs")
    adapter = RecordedAdapter(recorded, recorded_blobs, src.profile)
    approvals = ReplayApprovalPort(recorded)
    mint_clock, check_clock = recorded_token_clocks(recorded)
    principal = recorded[0].on_behalf_of
    # The default `gavel run` pipeline, cut at the adapter and the transport (owner decision 1): the gates,
    # every wrap and the real Dispatcher run as they did live; the RecordedAdapter serves the model responses
    # and one RecordedTransport every transport call, local and MCP. No server is launched and no tool runs.
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, executor), *extra_interceptors],
        log,
        Principal(user=principal, host="replay", elevation="standard", session_id=log.run_id),
        approvals,
        "replay",
        clock=mint_clock,
        dispatch_clock=check_clock,
        registry=registry,
        servers=src.servers,
        adapter=adapter,
        id_source=approvals.next_id,
        recorded=recorded,  # mid-run tools.listed are applied from the recording, never re-listed
        recorded_blobs=recorded_blobs,
        origin_run_id=recorded[0].run_id,
        executor=executor,
    )
    try:
        asyncio.run(
            run(
                src.task,
                profile=src.profile,
                port=pipeline,
                log=log,
                principal=principal,
                budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": src.profile_name,
                                   **({"toy": src.toy_on} if "toy" in src.config else {})},
                mode="replay",
            )
        )
    finally:
        log.close()
    # The clocks' first (a clock that cannot be served makes every later boundary differ), then the
    # transport's: a transport divergence lets the run go on (the call gets an error result), so the
    # adapter's, if any, came after it; an adapter divergence ends the run.
    divergence: ReplayDivergence | None = None
    for d in (
        *(getattr(c, "divergence", None) for c in (mint_clock, check_clock, executor.clock)),  # executor: settle, restore
        pipeline.replay_divergence,
        adapter.divergence,
    ):
        if d is not None:
            divergence = d
            break
    return Replayed(list(log.events), divergence)

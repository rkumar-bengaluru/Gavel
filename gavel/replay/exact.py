"""Exact replay: re-run the loop on recorded model/tool outputs and compare event streams."""

from __future__ import annotations

import asyncio
import dataclasses
import sys
from collections.abc import Sequence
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
from gavel.models.profiles import load_profile, profile_hash
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools import local_registry
from gavel.tools.servers import IMPLS, ServerSpec

__all__ = [
    "FidelityReport",
    "ReplayApprovalPort",
    "ReplayDivergence",
    "ReplayRefused",
    "compare_events",
    "replay_exact",
]


class ReplayRefused(Exception):
    """The source run cannot be replayed: a broken chain (design 3.2) or a malformed run."""


@dataclass(frozen=True)
class FidelityReport:
    equal: bool
    first_diff: dict | None
    events: int
    warning: str | None = None  # set when the source log was truncated and only its valid prefix replayed
    notes: tuple[str, ...] = ()  # environment differences between the recording and this replay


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


_ENVELOPE_IGNORED = {"ts", "run_id", "hash", "prev_hash", "mode"}


def _comparable(e: Event) -> dict[str, Any]:
    d = {k: v for k, v in e.to_dict().items() if k not in _ENVELOPE_IGNORED}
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


def _environment_notes(recorded: Any, now: dict[str, Any]) -> tuple[str, ...]:
    if not isinstance(recorded, dict):
        return ()
    return tuple(
        f"environment differs: {k} {recorded[k]} -> {now.get(k)}" for k in recorded if recorded[k] != now.get(k)
    )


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


def _first(recorded: Sequence[Event], kind: str) -> Event:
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


def replay_exact(
    run_dir: Path,
    out_dir: Path,
    *,
    extra_interceptors: Sequence[Interceptor] = (),
    run_id: str | None = None,
) -> FidelityReport:
    """Replay through the default `gavel run` pipeline; extra_interceptors adds any the run was recorded with.

    run_id names the replay log (the CLI passes the ULID it used for the replay folder). Raises ReplayRefused
    for a broken or malformed source run, and ReplayDivergence when replay cannot follow the recording.
    """
    run_dir = Path(run_dir)
    recorded, warning = _source(run_dir)
    if recorded[0].run_id != run_dir.name:
        raise ReplayRefused(
            f"run folder {run_dir.name!r} does not match the log's run_id {recorded[0].run_id!r}"
        )
    fp = _field(_first(recorded, kinds.RUN_STARTED).payload, "fingerprint", "run.started", dict)
    task = _field(_first(recorded, kinds.INPUT_RECEIVED).payload, "text", "input.received")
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
    registry = local_registry(servers)
    toy_on = config.get("toy", True)  # a launch fact (gavel run: off under --impl winsim unless --toy)
    if not isinstance(toy_on, bool):
        raise ReplayRefused("malformed run: the fingerprint's toy is not a boolean")
    if not toy_on:
        registry.set_definitions("toy", [], impl="local")
    # The executor's logic on the recorded clock, with the recorded authority (D7); the in-process one would
    # settle on MonotonicClock and really sleep (C12). Built first: a recording without one is refused here.
    port = config.get("port")
    if not isinstance(port, dict) or "executor" not in port:  # recorded before M3b Task 10; malformed: divergence
        raise ReplayRefused("recorded without config.port.executor (before M3b); re-record the run")
    executor = ReplayChangeExecutor(registry, recorded)
    log = EventLog.create(Path(out_dir), run_id=run_id or new_ulid())
    budgets = Budgets(tokens=profile.token_budget, wall_s=float("inf"))
    state = BudgetState()
    recorded_blobs = BlobStore(run_dir / "blobs")
    adapter = RecordedAdapter(recorded, recorded_blobs, profile)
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
        servers=servers,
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
                task,
                profile=profile,
                port=pipeline,
                log=log,
                principal=principal,
                budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": profile_name, **({"toy": toy_on} if "toy" in config else {})},
                mode="replay",
            )
        )
    finally:
        log.close()
    # The clocks' first (a clock that cannot be served makes every later boundary differ), then the
    # transport's: a transport divergence lets the run go on (the call gets an error result), so the
    # adapter's, if any, came after it; an adapter divergence ends the run.
    for clock in (mint_clock, check_clock, executor.clock):  # the executor's: settle and the rollback's restore
        if getattr(clock, "divergence", None) is not None:
            raise clock.divergence  # type: ignore[union-attr]
    if pipeline.replay_divergence is not None:
        raise pipeline.replay_divergence
    if adapter.divergence is not None:
        raise adapter.divergence
    notes = _environment_notes(fp.get("environment"), _first(log.events, kinds.RUN_STARTED).payload["fingerprint"]["environment"])
    return dataclasses.replace(compare_events(recorded, log.events), warning=warning, notes=notes)

"""The replay source and run, shared by exact and cut-point replay (M3c Task 5).

prepare() makes every refusal replay makes before anything runs; run_replay() re-runs the recorded pipeline, cut
at the model adapter and the transport, over a registry the caller builds (the shipped policy for exact replay, a
policy bundle for cut-point replay). Imports nothing from gavel.mcp (import contract 1).
"""

from __future__ import annotations

import asyncio
import dataclasses
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

from gavel.approval.port import ApprovalDecision
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import Event, EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.core.render import RENDER_POLICY
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.bundle import REQUIRED_BUNDLE, WAM_REQUIRED, WAM_SERVER, required_interceptors
from gavel.intercept.contract import ApprovalCard, Interceptor, Mode, Principal, ReplayDivergence
from gavel.intercept.pdp import AuthzRequest, PolicyDecision, request_sha256, valid_decision
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import ModelProfile, load_profile, profile_hash
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools.registry import ToolRegistry
from gavel.tools.servers import REPLAY_IMPLS, ServerSpec

__all__ = [
    "ENVELOPE_IGNORED", "PreRunDivergence", "ReplayApprovalPort", "ReplayRefused", "Replayed", "ServedDecider",
    "Source", "comparable", "prepare", "recorded_timeouts", "run_replay", "served_deciders",
]


class ReplayRefused(Exception):
    """The source run cannot be replayed: a broken chain (design 3.2) or a malformed run."""


class PreRunDivergence(ReplayDivergence):
    """A divergence prepare() finds before anything runs (budget:wall, a changed profile). Both replay modes
    report it as refused (exit 2), not as a run that differed."""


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
    """A recorded run that passed every refusal. The caller builds
    `local_registry(servers, policy=..., artifacts=artifacts, core=core_tools, profile_name=overlay_profile,
    qualify=qualify)` and, when toy_on is False, removes the toy definitions."""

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
    artifacts: bool  # config.port.artifacts (C10): the artifact tools were on, so replay turns them on
    budgets: Budgets  # config.budgets over the defaults (D3); replay never enforces wall_s (BudgetState.wall_clock)
    profile_overrides: dict  # config.profile_overrides: the run's overrides, re-recorded by run_replay
    core_tools: bool = False  # config.port.core_tools (M6 D5, F3b): written only when on, so absent means off
    overlay_profile: str | None = None  # config.port.overlay_profile (M6 D14, F3b): absent means no overlay
    qualify: bool = False  # config.port.qualify (M6 D16, F3c): written only when on; the canaries and allow_probe


@dataclass(frozen=True)
class Replayed:
    events: list[Event]
    divergence: ReplayDivergence | None  # the first boundary the recording could not serve, in exact replay's order
    served_timeouts: int = 0  # recorded gate timeouts served as replay boundaries, not re-evaluated (plan C9)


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
    """The recorded events, refusing a broken chain (design 3.2) and a sealed log with any byte after its
    run.finished line. A truncated log (a crashed run, never sealed) replays its valid prefix with a warning, so
    it stays inspectable (4.7)."""
    path = run_dir / "events.jsonl"
    report = verify_log(path)
    if report.status == "broken":
        raise ReplayRefused(f"source log broken at seq {report.first_bad_seq}: {report.reason}")
    recorded, _ = read_events(path)
    if not recorded:
        raise ReplayRefused(f"source log has no events: {report.reason or 'empty'}")
    fin = next((e for e in recorded if e.kind == kinds.RUN_FINISHED), None)
    if fin is not None:  # the log is sealed: nothing may follow the seal, newline or not
        raw = path.read_bytes()
        # fin.seq is its line index: verify_log guarantees 0-based contiguous seqs (a gap is "broken").
        extra = len(raw) - len(b"\n".join(raw.split(b"\n")[: fin.seq + 1])) - 1
        if extra > 0:
            raise ReplayRefused(f"bytes after run.finished: {extra} bytes follow seq {fin.seq}")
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


def _budgets(config: dict, profile: ModelProfile) -> Budgets:
    """The run's Budgets: the profile's defaults, over config.budgets when the run recorded non-default ones (D3).
    A recorded wall_s (null: unbounded) is rebuilt so the fingerprint agrees; replay's BudgetState never enforces it."""
    rec = config.get("budgets", {})
    if not isinstance(rec, dict) or any(type(rec.get(k)) is not int for k in rec if k != "wall_s") \
            or not set(rec) <= {"steps", "tokens", "parse_failures", "wall_s"} \
            or ("wall_s" in rec and rec["wall_s"] is not None and type(rec["wall_s"]) not in (int, float)):
        raise ReplayRefused("malformed run: config.budgets needs integer steps, tokens, parse_failures (and a "
                            "number or null wall_s)")
    rec = {**rec, **({"wall_s": float("inf")} if "wall_s" in rec and rec["wall_s"] is None else {})}
    return Budgets(**{"tokens": profile.token_budget, **rec})


def _servers(config: dict) -> list[ServerSpec]:
    """The recorded servers, rebuilt from the fingerprint's config.port.servers for the fingerprint comparison
    only (rulings C18): nothing is launched in replay. The scenario itself is not recorded (only its hash), so
    no factory is called; the spec's fingerprint() equals the recorded entry by construction. Each is marked
    `replayed` (M4a C1): it launches nothing."""
    port = config.get("port")
    rows = port.get("servers", []) if isinstance(port, dict) else []
    if not isinstance(rows, list):
        raise ReplayRefused("malformed run: config.port.servers is not a list")
    out = []
    for row in rows:
        impl = _field(row, "impl", "a recorded server")
        name = _field(row, "name", "a recorded server")
        if impl not in REPLAY_IMPLS:  # D27: the test fake's impl too, never offered to `tools pin`
            raise ReplayRefused(f"unknown server impl {impl!r}")
        if name not in REPLAY_IMPLS[impl]:
            raise ReplayRefused(f"server {name!r} is not served by impl {impl!r}")
        launch = _field(row, "launch", "a recorded server", dict)
        commit = row.get("commit")
        if commit is not None and not isinstance(commit, str):
            raise ReplayRefused("malformed run: a recorded server has no commit")
        out.append(ServerSpec(
            name=name, impl=impl, executable=sys.executable, argv=(), package=_field(row, "package", "a recorded server"),
            commit=commit, launch=tuple(sorted(launch.items())), replayed=True,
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
    config = _field(fp, "config", "the fingerprint", dict)
    port = config.get("port")
    if isinstance(port, dict) and "executor" in port and "policy_rules_hash" not in port:  # D5, after M3b's check
        raise ReplayRefused("recorded before M4b-1 (no PolicyGate); re-record the run")
    rows = port.get("interceptors") if isinstance(port, dict) and "executor" in port else None
    if isinstance(rows, list) and not any(isinstance(r, dict) and r.get("id") == "target_resolve" for r in rows):
        raise ReplayRefused("recorded before M4b-1 T8 (no TargetResolve); re-record the run")  # P9
    # M6 D11, D17: v4 marks the small-model tool interface; every older recording is pre-M6 (F30: the recorded value)
    if config.get("render_policy") != RENDER_POLICY:
        raise ReplayRefused(
            f"recorded with render policy {config.get('render_policy')} (before M6); re-record the run")
    fin = next((e.payload for e in reversed(recorded) if e.kind == kinds.RUN_FINISHED), {})
    if fin.get("reason") == "budget:wall":
        raise PreRunDivergence(0, "replayable run", "budget:wall run is not exactly replayable")
    profile_name = _field(config, "profile_name", "the fingerprint")
    overrides = config.get("profile_overrides", {})
    if not isinstance(overrides, dict):
        raise ReplayRefused("malformed run: config.profile_overrides is not a mapping")
    qualify = isinstance(port, dict) and "qualify" in port  # D16, F3c: a qualify run's profile may rotate (probe)
    if qualify and port["qualify"] is not True:  # written only as true (P2)
        raise ReplayRefused("malformed run: config.port.qualify is not true")
    try:
        profile = load_profile(profile_name, overrides, allow_probe=qualify)
    except Exception as exc:  # any unreadable profile refuses the replay
        raise ReplayRefused(f"cannot load profile {profile_name!r}: {type(exc).__name__}: {exc}") from exc
    recorded_hash = _field(config, "profile_hash", "the fingerprint")
    if profile_hash(profile) != recorded_hash:
        raise PreRunDivergence(0, recorded_hash, profile_hash(profile))
    servers = _servers(config)
    toy_on = config.get("toy", True)  # a launch fact (gavel run: off under --impl winsim unless --toy)
    if not isinstance(toy_on, bool):
        raise ReplayRefused("malformed run: the fingerprint's toy is not a boolean")
    if not isinstance(port, dict) or "executor" not in port:  # recorded before M3b Task 10; malformed: divergence
        raise ReplayRefused("recorded without config.port.executor (before M3b); re-record the run")
    executor = port["executor"]  # what ReplayChangeExecutor reads (_recorded_executor), checked before anything runs
    if not isinstance(executor, dict) or not isinstance(executor.get("id"), str) \
            or executor.get("authority") not in ("gavel", "broker"):
        raise ReplayRefused("malformed run: config.port.executor needs a string id and authority gavel or broker")
    artifacts = port.get("artifacts")  # written by every M4a recording (C10); a pre-M4a one is refused above (C9)
    if not isinstance(artifacts, bool):
        raise ReplayRefused("malformed run: config.port.artifacts is not a boolean")
    if not isinstance(port.get("approval_port"), bool):  # written by every M4a recording (Task 12)
        raise ReplayRefused("malformed run: config.port.approval_port is not a boolean")
    if "core_tools" in port and port["core_tools"] is not True:  # written only as true (P2)
        raise ReplayRefused("malformed run: config.port.core_tools is not true")
    overlay = port.get("overlay_profile")  # written only when a manifest declares an overlay for the profile (P2)
    if "overlay_profile" in port and not (isinstance(overlay, str) and overlay):
        raise ReplayRefused("malformed run: config.port.overlay_profile is not a profile name")
    _policy_deciders(port)
    return Source(run_dir, recorded, warning, fp, config, task, profile_name, profile, servers, toy_on, artifacts,
                  _budgets(config, profile), overrides, "core_tools" in port, overlay, qualify)


def _policy_deciders(port: dict) -> tuple[str, ...]:
    """config.port.policy_deciders (M3 C): written only when non-empty, as a list of "<id>@<version>"."""
    if "policy_deciders" not in port:
        return ()
    names = port["policy_deciders"]
    if not isinstance(names, list) or not names or not all(
            isinstance(n, str) and all(n.rpartition("@")[::2]) for n in names):
        raise ReplayRefused("malformed run: config.port.policy_deciders is not a list of id@version")
    return tuple(names)


class ServedDecider:
    """An external policy decider in exact replay (M3 C ruling 2): it answers each (step_id, call_id, occurrence)
    with the recorded decision and is never called. A missing key or another request hash sets `divergence` and
    denies replay_divergence."""

    def __init__(self, id: str, version: str, entries: dict[tuple[str | None, str, int], tuple[int, dict]]) -> None:
        self.id, self.version, self.entries = id, version, entries
        self.divergence: ReplayDivergence | None = None

    async def decide(self, req: AuthzRequest) -> PolicyDecision:  # the protocol's; PolicyGate calls decide_at
        raise RuntimeError("a served decider is asked by decide_at")

    async def decide_at(self, key: tuple[str | None, str, int], req: AuthzRequest) -> PolicyDecision | None:
        """The recorded outcome: a decision, a re-raise under the recorded type name, or None for a recorded
        invalid_decision (the gate denies it as it did live). Anything else is a divergence."""
        got = request_sha256(req)
        seq, entry = self.entries.get(key, (None, None))
        if isinstance(entry, dict) and entry.get("request_sha256") == got:
            if entry.get("error") == "invalid_decision":
                return None
            if entry.get("error") == "raised" and isinstance(name := entry.get("exception"), str) and name:
                raise type(name, (Exception,), {})("recorded external decider error")
            if "error" not in entry and {"effect", "rule_ids", "reason", "obligations"} <= entry.keys() and valid_decision(
                    d := PolicyDecision(entry["effect"], entry["rule_ids"], entry["reason"], entry["obligations"])):
                return dataclasses.replace(d, rule_ids=tuple(d.rule_ids), obligations=tuple(d.obligations))
        self.divergence = self.divergence or ReplayDivergence(
            0 if seq is None else seq,
            f"a recorded decision of {self.id}@{self.version} at {key}" if entry is None
            else (entry.get("request_sha256") if isinstance(entry, dict) else entry), got, at="event seq")
        return PolicyDecision("deny", ("replay_divergence",))


def served_deciders(recorded: Sequence[Event], names: Sequence[str]) -> list[ServedDecider]:
    """One ServedDecider per recorded "<id>@<version>", from the policy gate's pre_tool_call decision.made events.
    The occurrence counts every such event of its (step_id, call_id), as PolicyGate counts its evaluations; a served
    timeout is counted here but never evaluated, so a later re-evaluation of that call diverges (fails closed).
    Two entries of one decider in one event are malformed: that key diverges."""
    gate = f"{PolicyGate.id}@{PolicyGate.version}"
    counts: dict[tuple[str | None, str], int] = {}
    entries: dict[str, dict] = {n: {} for n in names}
    for e in recorded:
        if e.kind != kinds.DECISION_MADE or e.payload.get("interceptor") != gate \
                or e.payload.get("hook") != "pre_tool_call":
            continue
        call = (e.step_id, e.payload.get("call_id"))
        n = counts[call] = counts.get(call, -1) + 1
        for x in e.payload.get("external", ()):
            if isinstance(x, dict) and x.get("decider") in entries:
                at = entries[x["decider"]]
                at[(*call, n)] = (e.seq, {} if (*call, n) in at else x)  # {}: no hash matches, so it diverges
    return [ServedDecider(*name.rsplit("@", 1), entries[name]) for name in names]


def recorded_timeouts(recorded: Sequence[Event]) -> dict[tuple[Any, ...], frozenset[int]]:
    """Plan C9: per key (hook, step_id, call_id, interceptor), the 0-based occurrence indices (counting every
    decision.made with that key) whose reason is host_error:timeout. Replay serves each as a boundary. A gate that
    itself returned Deny("host_error:timeout") is served too: its evaluate is skipped in replay, with the same
    recorded verdict."""
    counts: dict[tuple[Any, ...], int] = {}
    out: dict[tuple[Any, ...], set[int]] = {}
    for e in recorded:
        if e.kind != kinds.DECISION_MADE:
            continue
        key = (e.payload.get("hook"), e.step_id, e.payload.get("call_id"), e.payload.get("interceptor"))
        n = counts[key] = counts.get(key, -1) + 1
        if e.payload.get("reason") == "host_error:timeout":
            out.setdefault(key, set()).add(n)
    return {k: frozenset(v) for k, v in out.items()}


def _apply_recorded_modes(
    config: dict, members: Sequence[Interceptor], extras: Sequence[Interceptor], servers: Sequence[ServerSpec],
) -> None:
    """Give each built member its recorded mode from config.port.interceptors. ReplayRefused (before out_dir is
    made) for a duplicate row, a required member missing or recorded off, a member whose recorded version
    differs, or a recorded id replay cannot build (not built in, not among the extras). With windows-admin-mcp
    among the servers, wam_config is required in enforce (check_bundle, design 5.7)."""
    rows = config["port"].get("interceptors", [])
    if not isinstance(rows, list):
        raise ReplayRefused("malformed run: config.port.interceptors is not a list")
    by_id = {i.id: i for i in members}
    required = {*REQUIRED_BUNDLE, *((WAM_REQUIRED,) if any(s.name == WAM_SERVER for s in servers) else ())}
    extra_ids = {i.id for i in extras}
    unknown, seen = [], set()
    for row in rows:
        rid = _field(row, "id", "a recorded interceptor")
        if rid in seen:
            raise ReplayRefused(f"malformed run: duplicate recorded interceptor {rid}")
        seen.add(rid)
        version = _field(row, "version", f"recorded interceptor {rid}")
        mode = _field(row, "mode", f"recorded interceptor {rid}")
        member = by_id.get(rid)
        if member is None:
            if rid not in extra_ids:
                unknown.append(rid)
            continue
        if version != member.version:
            raise ReplayRefused(f"recorded with {rid}@{version}; replay builds {rid}@{member.version}")
        if mode not in get_args(Mode):
            raise ReplayRefused(f"malformed run: recorded interceptor {rid} has mode {mode!r}")
        if rid in required and (mode == "off" or (rid == WAM_REQUIRED and mode != "enforce")):
            # check_bundle would refuse it after out_dir is made (shadow is allowed in replay, except wam_config)
            raise ReplayRefused(f"malformed run: required interceptor {rid} recorded {mode}")
        member.mode = mode
    if lacking := [rid for rid in [*REQUIRED_BUNDLE, WAM_REQUIRED] if rid in required and rid not in seen]:
        raise ReplayRefused(f"malformed run: recorded rows lack required interceptor {', '.join(lacking)}")
    if unknown:
        raise ReplayRefused(
            f"recorded with interceptors replay cannot build: {', '.join(sorted(unknown))}; "
            "pass them as extra_interceptors")


def run_replay(
    src: Source,
    out_dir: Path,
    registry: ToolRegistry,
    *,
    run_id: str | None,
    extra_interceptors: Sequence[Interceptor] = (),
    executor_factory: Callable[..., ReplayChangeExecutor] = ReplayChangeExecutor,
) -> Replayed:
    """Re-run the recorded loop through the default `gavel run` pipeline over `registry`, in mode "replay"; the
    replay log is out_dir (named run_id). Returns its events, the first divergence a boundary reported and the
    recorded gate timeouts it served (C9). The built-in members take their recorded modes; ReplayRefused, before
    out_dir is made, for a recorded interceptor replay cannot build."""
    recorded = src.recorded
    # The executor's logic on the recorded clock, with the recorded authority (D7); the in-process one would
    # settle on MonotonicClock and really sleep (C12).
    recorded_blobs = BlobStore(src.run_dir / "blobs")
    # The probe server live used (Task 3); inherited ledger entries and their snapshots come from the recording (D19).
    executor = executor_factory(registry, recorded, servers=src.servers, recorded_blobs=recorded_blobs)
    budgets = src.budgets
    state = BudgetState(wall_clock=False)  # the wall budget is the live run's, not the replay's
    served = served_deciders(recorded, _policy_deciders(src.config["port"]))  # M3 C: never the live deciders
    members = required_interceptors(registry, budgets, state, executor, deciders=served)
    _apply_recorded_modes(src.config, members, extra_interceptors, src.servers)
    log = EventLog.create(Path(out_dir), run_id=run_id or new_ulid())
    adapter = RecordedAdapter(recorded, recorded_blobs, src.profile)
    approvals = ReplayApprovalPort(recorded)
    mint_clock, check_clock = recorded_token_clocks(recorded)
    principal = recorded[0].on_behalf_of
    # The default `gavel run` pipeline, cut at the adapter and the transport (owner decision 1): the gates,
    # every wrap and the real Dispatcher run as they did live; the RecordedAdapter serves the model responses
    # and one RecordedTransport every transport call, local and MCP. No server is launched and no tool runs.
    pipeline = Pipeline(
        [*members, *extra_interceptors],
        log,
        Principal(user=principal, host="replay", elevation="standard", session_id=log.run_id),
        approvals if src.config["port"]["approval_port"] else None,  # no port live, no port in replay (Task 12)
        "replay",
        clock=mint_clock,
        dispatch_clock=check_clock,
        registry=registry,
        servers=src.servers,
        adapter=adapter,
        id_source=approvals.next_id,  # the recorded approval ids, with or without a port
        recorded=recorded,  # mid-run tools.listed are applied from the recording, never re-listed
        recorded_blobs=recorded_blobs,
        origin_run_id=recorded[0].run_id,
        executor=executor,
        recorded_timeouts=recorded_timeouts(recorded),  # C9: served, not awaited
        artifacts=src.artifacts,  # C10: the same config.port.artifacts, so the fingerprints agree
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
                                   **({"profile_overrides": src.profile_overrides} if src.profile_overrides else {}),
                                   **({"toy": src.toy_on} if "toy" in src.config else {})},
                mode="replay",
            )
        )
    finally:
        log.close()
    # The clocks' first (a clock that cannot be served makes every later boundary differ), then the
    # transport's: a transport divergence lets the run go on (the call gets an error result), so the
    # adapter's, if any, came after it; an adapter divergence ends the run. A served decider's comes first of all:
    # its deny changes everything after it (M3 C).
    divergence: ReplayDivergence | None = None
    for d in (
        *(s.divergence for s in served),
        *(getattr(c, "divergence", None) for c in (mint_clock, check_clock, executor.clock)),  # executor: settle, restore
        pipeline.replay_divergence,
        adapter.divergence,
    ):
        if d is not None:
            divergence = d
            break
    return Replayed(list(log.events), divergence, pipeline.served_timeouts)

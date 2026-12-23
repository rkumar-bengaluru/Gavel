"""Cut-point replay for policy regression (design 11.2, plan C1, C3, C4).

The recorded run is re-run under a policy bundle with exact replay's machinery: every model and tool event is
served from the log, the gates (the cut points) run again. The report names the first decision that differs from
the recording; after it the recorded trajectory is no longer valid, so nothing more is compared. Imports nothing
from gavel.mcp (import contract 1).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from gavel.core import kinds
from gavel.core.events import Event
from gavel.intercept.contract import ReplayDivergence
from gavel.replay.source import ReplayRefused, comparable, prepare, run_replay
from gavel.tools import local_registry
from gavel.tools.policy import PolicyBundle

__all__ = ["CallOutcome", "CutPointReport", "Divergence", "call_outcomes", "replay_cut_point"]

Verdict = Literal["Allow", "Escalate", "Deny", "Halt", "Substitute"]
_PRECEDENCE: dict[str, int] = {"Allow": 0, "Substitute": 1, "Escalate": 2, "Deny": 3, "Halt": 4}  # C3
_AS_VERDICT = {"Warn": "Allow"}  # Transform and Abstain decide nothing
MAX_TEXT = 80


@dataclass(frozen=True)
class CallOutcome:
    step_id: str | None
    call_id: str
    tool: str | None
    args_hash: str | None
    verdict: Verdict
    by: str  # the logged interceptor verbatim (e.g. approval_gate@1); "auto" for an Allow nobody decided
    reason: str | None
    shadow: tuple[tuple[str, str], ...]  # sorted (interceptor, verdict) of the shadow decisions


@dataclass(frozen=True)
class Divergence:
    kind: Literal["decision", "trajectory"]
    seq: int
    step_id: str | None
    tool: str | None
    args: str  # the call's tool.proposed args, JSON with sorted keys, cut to 80 characters
    recorded: str
    new: str


@dataclass(frozen=True)
class CutPointReport:
    run_id: str
    calls: int  # outcome pairs compared before the divergence, or all of them
    divergence: Divergence | None
    replay_dir: Path
    served_timeouts: int  # recorded gate timeouts served as replay boundaries (C9)
    warning: str | None = None  # the source log was truncated (a crashed run): only its valid prefix replayed


def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _pre_tool_decision(e: Event | None) -> bool:
    return (e is not None and e.kind == kinds.DECISION_MADE and e.payload.get("hook") == "pre_tool_call"
            and isinstance(e.payload.get("call_id"), str))


def _call_key(e: Event | None) -> tuple[str | None, str] | None:
    call_id = e.payload.get("call_id") if e is not None else None
    return (e.step_id, call_id) if e is not None and isinstance(call_id, str) else None


def call_outcomes(events: Sequence[Event]) -> list[CallOutcome]:
    """Each call's merged pre_tool_call outcome (C3), in first-seen order of (step_id, call_id)."""
    groups: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
    for e in events:
        if _pre_tool_decision(e):
            groups.setdefault(_call_key(e), []).append(e.payload)  # type: ignore[arg-type]
    out = []
    for (step_id, call_id), decisions in groups.items():
        first = decisions[0]
        shadow = tuple(sorted((str(d.get("interceptor")), str(d.get("verdict")))
                              for d in decisions if d.get("mode") == "shadow"))
        winner: dict[str, Any] | None = None
        verdict = "Allow"
        for d in decisions:
            if d.get("mode") == "shadow":
                continue
            v = _AS_VERDICT.get(str(d.get("effective")), str(d.get("effective")))
            if v in _PRECEDENCE and (winner is None or _PRECEDENCE[v] > _PRECEDENCE[verdict]):
                winner, verdict = d, v
        by = str(winner["interceptor"]) if winner is not None else "auto"
        reason = (winner.get("reason") or None) if winner is not None else None
        out.append(CallOutcome(step_id, call_id, first.get("tool"), first.get("args_hash"), verdict,  # type: ignore[arg-type]
                               by, reason, shadow))
    return out


def _cut_comparable(e: Event) -> dict[str, Any]:
    """Exact replay's comparison minus the fields that differ only because the policy changed (C4)."""
    d = comparable(e)
    payload = d["payload"]
    if e.kind == kinds.RUN_STARTED and isinstance(payload.get("fingerprint"), dict):
        fp = copy.deepcopy(payload["fingerprint"])
        port = fp.get("config", {}).get("port") if isinstance(fp.get("config"), dict) else None
        if isinstance(port, dict):
            port.pop("manifest_bundle_hash", None)
            port.pop("policy_lists_hash", None)
            port.pop("policy_rules_hash", None)
        d["payload"] = {**payload, "fingerprint": fp}
    elif e.kind == kinds.APPROVAL_RESOLVED and isinstance(payload.get("token"), dict):
        d["payload"] = {**payload, "token": {k: v for k, v in payload["token"].items()
                                       if k not in ("manifest_hash", "policy_hash")}}
    elif e.kind == kinds.MANIFEST_LOADED:
        d["payload"] = {k: v for k, v in payload.items() if k != "bundle_hash"}
    return d


def _first_unequal(recorded: Sequence[Event], replayed: Sequence[Event]) -> int | None:
    for i, (a, b) in enumerate(zip(recorded, replayed, strict=False)):
        if _cut_comparable(a) != _cut_comparable(b):
            return i
    return None if len(recorded) == len(replayed) else min(len(recorded), len(replayed))


def _outcome_text(o: CallOutcome | None) -> str:
    if o is None:
        return "no decision"
    if o.by == "auto":
        return f"{o.verdict} (auto)"
    return f"{o.verdict} ({o.by}: {o.reason})" if o.reason else f"{o.verdict} ({o.by})"


def _outcome_texts(a: CallOutcome | None, b: CallOutcome | None) -> tuple[str, str]:
    """The two outcomes' texts, made to differ when only the shadow verdicts (or the call) differ."""
    ta, tb = _outcome_text(a), _outcome_text(b)
    if ta == tb and a is not None and b is not None:
        ta, tb = (f"{t}; shadow {', '.join(f'{i} {v}' for i, v in o.shadow) or 'none'}" for t, o in ((ta, a), (tb, b)))
    if ta == tb and a is not None and b is not None:
        ta, tb = f"{ta}; {a.tool} {a.args_hash}", f"{tb}; {b.tool} {b.args_hash}"
    return ta, tb


def _event_text(e: Event | None) -> str:
    if e is None:
        return "end of log"
    if e.kind != kinds.DECISION_MADE:
        return e.kind
    p = e.payload
    return f"{p.get('effective')} ({p.get('interceptor')}: {p.get('reason') or ''})"


def _proposed_args(key: tuple[str | None, str] | None, *streams: Sequence[Event]) -> str:
    for events in streams:
        for e in events:
            if e.kind == kinds.TOOL_PROPOSED and _call_key(e) == key:
                return _cut(json.dumps(e.payload.get("args"), sort_keys=True, ensure_ascii=False))
    return ""


def _field_text(a: Event | None, b: Event | None) -> tuple[str, str]:
    """`<kind>` when the kinds differ, else `<kind>.<first differing field>=<value>` on each side (payload keys
    one level down; the value as compact JSON, `(absent)` for a missing key), cut to 80 characters."""
    if a is None or b is None or a.kind != b.kind:
        return _cut(a.kind if a is not None else "end of log"), _cut(b.kind if b is not None else "end of log")
    da, db = _cut_comparable(a), _cut_comparable(b)
    field = next((f for f in da if da[f] != db.get(f)), "")
    va, vb = da.get(field, _ABSENT), db.get(field, _ABSENT)
    if field == "payload":
        pa, pb = da["payload"], db["payload"]
        key = next((k for k in [*pa, *(k for k in pb if k not in pa)] if pa.get(k, _ABSENT) != pb.get(k, _ABSENT)),
                   None)
        if key is not None:
            field, va, vb = f"payload.{key}", pa.get(key, _ABSENT), pb.get(key, _ABSENT)
    name = field.removeprefix("payload.")
    return _cut(f"{a.kind}.{name}={_compact(va)}"), _cut(f"{b.kind}.{name}={_compact(vb)}")


_ABSENT = object()


def _compact(v: Any) -> str:
    if v is _ABSENT:
        return "(absent)"
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _tool_of(e: Event | None) -> str | None:
    if e is None:
        return None
    t = e.payload.get("tool", e.payload.get("name"))
    return t if isinstance(t, str) else None


def _find(
    recorded: Sequence[Event], replayed: Sequence[Event], replay_divergence: ReplayDivergence | None
) -> tuple[Divergence | None, tuple[str | None, str] | None]:
    """The first divergence (plan Task 5) and, for a decision divergence, its call: a decision divergence when
    the first unequal event is a call's pre_tool_call decision or belongs to a call whose outcome changed, else a
    trajectory divergence. A boundary replay could not serve, with every event equal, is still a trajectory
    divergence, never 'none'."""
    s = _first_unequal(recorded, replayed)
    if s is None:
        if replay_divergence is None:
            return None, None
        return Divergence("trajectory", len(recorded), None, None, "", _cut(str(replay_divergence.expected)),
                          _cut(str(replay_divergence.got))), None
    rec_out = {(o.step_id, o.call_id): o for o in call_outcomes(recorded)}
    new_out = {(o.step_id, o.call_id): o for o in call_outcomes(replayed)}
    a = recorded[s] if s < len(recorded) else None
    b = replayed[s] if s < len(replayed) else None
    key = next((_call_key(e) for e in (a, b) if _pre_tool_decision(e)), None)
    if key is None:
        key = next((k for k in (_call_key(a), _call_key(b)) if k is not None and rec_out.get(k) != new_out.get(k)),
                   None)
    if key is not None:
        ra, nb = rec_out.get(key), new_out.get(key)
        texts = _outcome_texts(ra, nb) if ra != nb else (_event_text(a), _event_text(b))
        tool = next((o.tool for o in (ra, nb) if o is not None), None) or _tool_of(a) or _tool_of(b)
        return Divergence("decision", s, key[0], tool, _proposed_args(key, recorded, replayed), *texts), key
    ev = a if a is not None else b
    ekey = _call_key(ev)
    return Divergence("trajectory", s, ev.step_id if ev is not None else None, _tool_of(ev),
                      _proposed_args(ekey, recorded, replayed) if ekey is not None else "", *_field_text(a, b)), None


def _calls_before(recorded: Sequence[Event], d: Divergence | None, key: tuple[str | None, str] | None) -> int:
    """Outcome pairs compared before the divergence (all of them with none): calls first decided before its seq,
    the diverging call excepted."""
    first_seq: dict[tuple[str | None, str], int] = {}
    for i, e in enumerate(recorded):
        if _pre_tool_decision(e):
            first_seq.setdefault(_call_key(e), i)  # type: ignore[arg-type]
    if d is None:
        return len(first_seq)
    return sum(1 for k, i in first_seq.items() if i < d.seq and k != key)


def replay_cut_point(run_dir: Path, out_dir: Path, policy: PolicyBundle, *, run_id: str | None = None) -> CutPointReport:
    """Re-run a recorded run under `policy` and report its first divergence (design 11.2). Raises ReplayRefused
    as exact replay does; a prepare-time ReplayDivergence (budget:wall, a changed profile) is refused too."""
    try:
        src = prepare(Path(run_dir))
    except ReplayDivergence as exc:
        raise ReplayRefused(str(exc)) from exc
    if "policy_deciders" in src.config["port"]:  # M3 C ruling 2: only exact replay serves them
        raise ReplayRefused("recorded with external policy deciders; cut-point replay cannot serve them")
    registry = local_registry(src.servers, policy=policy, artifacts=src.artifacts, **({"core": True} if src.core_tools else {}),
                              **({"profile_name": src.overlay_profile} if src.overlay_profile else {}),
                              **({"qualify": src.qualify} if src.qualify else {}))  # F3c: only when recorded
    if not src.toy_on:
        registry.set_definitions("toy", [], impl="local")
    replayed = run_replay(src, Path(out_dir), registry, run_id=run_id)
    d, key = _find(src.recorded, replayed.events, replayed.divergence)
    return CutPointReport(src.recorded[0].run_id, _calls_before(src.recorded, d, key), d, Path(out_dir),
                          replayed.served_timeouts, src.warning)

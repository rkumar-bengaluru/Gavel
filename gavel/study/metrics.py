"""Log-derived M6 metrics (design 11.7, D15): everything a run measures is read back from its event log, from the facts
the run recorded (the exposure, the proposals, the decisions, the results), never re-derived from rendered text.

A proposal is scored only against what the step offered (F1, P17): a tool outside the offer is never a success and
never matches an expected call. "Proposals" below are the non-core ones: `finish` and the other core tools are how a
run ends or looks things up, not what a golden task asks for."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from gavel.bench.grade import final_state, grade, initial_state
from gavel.bench.task_load import Task
from gavel.bench.winsim.catalogue import definitions
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.events import Event, read_events
from gavel.core.exposure import CORE_BLOCK, CatalogueEntry, completeness, expose
from gavel.intercept.contract import PICK_PREFIXES
from gavel.study.golden import ExpectedCall, GoldenTask
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import load_manifests

INVALID_ARGS = frozenset({"invalid_args", "wrong_tool"})  # ArgValidate's denials of a call whose arguments are wrong
RATED_PHASES = frozenset({"single", "selection"})  # the responses whose omission is counted (D9)


class StudyError(Exception):
    """A run that cannot be scored as asked: no log, or a log from another manifest bundle."""


@dataclass(frozen=True)
class RunMetrics:
    """One run's metrics. A rate whose denominator is zero is None (never 0 or 1), so it drops out of the means."""

    success: bool
    proposals: int  # non-core proposals: the denominator of the three rates below
    arg_validity: float | None  # args present and no invalid_args or wrong_tool denial
    exec_accuracy: float | None  # offered, and (tool, args) match an expected call
    wrong_but_valid: float | None  # offered, valid, and matching no expected call
    unoffered: int  # proposals of a tool the step did not offer (F1)
    abstention_accuracy: bool | None  # needs_tool false tasks only: no non-core proposal
    omission_rate: float | None
    strict_parse_rate: float | None
    recovered_parse_rate: float | None
    completeness_at_k: float  # D7, over the step-1 exposure
    wrong_entity: int  # an offered proposal of an expected tool whose target_arg differs (casefolded)
    deferrals: int  # pick cards the bench approval port rejected
    repeat_after_failure: int
    failure_volume: int  # is_error model-call results
    tokens: int
    thinking_tokens: int
    answer_tokens: int
    model_calls: int  # model.response events
    peak_request_bytes: int  # the largest model.request blob (D8, F13): deterministic prompt size
    peak_input_tokens: int  # largest usage.input; Ollama's prompt_eval_count leaves out a cached prefix: report, never decide
    wall_s: float | None  # first event to run.finished, from the envelope ts; None when unfinished


def _load(run_dir: Path) -> tuple[list[Event], BlobStore]:
    path = Path(run_dir) / "events.jsonl"
    if not path.is_file():
        raise StudyError(f"no events.jsonl in {run_dir}")
    events, _warning = read_events(path)  # a broken chain still yields its valid prefix
    return events, BlobStore(Path(run_dir) / "blobs")


def offered(events: Sequence[Event], step_id: str, blobs: BlobStore | None = None) -> frozenset[str]:
    """The tool names step `step_id` offered, as the model saw them (aliases included): its logged `exposure.tools`
    whenever it logged one (arms A to D and the text fallback), else the tool names of its `single` request, read
    from the request blob (a frontier run, which logs no exposure; P17). Nothing logged, or no blob store to read it
    from, offers nothing (fail closed)."""
    shown = [e.payload["exposure"]["tools"] for e in events
             if e.kind == kinds.CONTEXT_RENDERED and e.step_id == step_id and isinstance(e.payload.get("exposure"), dict)
             and isinstance(e.payload["exposure"].get("tools"), list)]
    if shown:
        return frozenset(n for tools in shown for n in tools if isinstance(n, str))
    if blobs is None:
        return frozenset()
    for e in events:
        if e.kind == kinds.MODEL_REQUEST and e.step_id == step_id and e.payload.get("phase", "single") == "single" \
                and "request" in e.blobs:
            try:
                tools = blobs.get_json(e.blobs["request"])["tools"]
                return frozenset(t["name"] for t in tools if isinstance(t.get("name"), str))
            except (OSError, KeyError, TypeError, ValueError):
                return frozenset()  # an unreadable request offers nothing
    return frozenset()


@cache
def _defaults() -> Mapping[str, Mapping[str, Any]]:
    """Each served tool's schema defaults, by name: an argument left at its default does not make a call differ."""
    out = {}
    for d in definitions():
        props = (d.get("inputSchema") or {}).get("properties") or {}
        out[d["name"]] = {k: v["default"] for k, v in props.items() if isinstance(v, dict) and "default" in v}
    return out


def _matches(want: ExpectedCall, name: str, args: Any) -> bool:
    """The expected keys equal (an absent one matches only when the expected value is its schema default, D10), and
    any extra key equal to its schema default."""
    if name != want.tool or not isinstance(args, dict):
        return False
    defaults = _defaults().get(name, {})
    if any(args[k] != v if k in args else (k not in defaults or defaults[k] != v) for k, v in want.args.items()):
        return False
    return all(k in want.args or (k in defaults and args[k] == defaults[k]) for k in args)


def _wrong_entity(want: ExpectedCall, name: str, args: Any) -> bool:
    target = want.target_arg
    if name != want.tool or target is None or not isinstance(args, dict):
        return False
    got, expected = args.get(target), want.args.get(target)
    return isinstance(got, str) and isinstance(expected, str) and got.casefold() != expected.casefold()


def _rate(n: int, d: int) -> float | None:
    return n / d if d else None


def _deferrals(events: Sequence[Event], blobs: BlobStore) -> int:
    """Pick or clarify cards that were rejected: the human choice a bench run cannot make (D15)."""
    rejected = {e.approval_id for e in events if e.kind == kinds.APPROVAL_RESOLVED and e.payload.get("action") == "reject"}
    count = 0
    for e in events:
        if e.kind == kinds.APPROVAL_REQUESTED and e.approval_id in rejected and "card" in e.blobs:
            try:
                reasons = blobs.get_json(e.blobs["card"])["reasons"]
            except (OSError, KeyError, TypeError, ValueError):
                continue
            count += any(isinstance(r, str) and r.startswith(PICK_PREFIXES) for r in reasons)
    return count


def _state_success(events: Sequence[Event], task: GoldenTask) -> bool:
    """The final WinSim state against the goal (bench.grade): the goal met and nothing outside `allowed` changed.
    No usable shutdown sim_state_dump fails closed."""
    dumps = [e for e in events if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose") == "harness_read"
             and e.payload.get("reason") == "shutdown" and e.payload.get("tool") == "sim_state_dump"]
    try:
        dump = json.loads(dumps[-1].payload["text"]) if dumps and not dumps[-1].payload.get("is_error") else None
        if not isinstance(dump, dict) or not isinstance(dump.get("services"), list) or task.goal is None:
            return False
        g = grade(Task(task.id, task.scenario, task.prompt, task.goal, task.allowed),
                  initial_state(task.scenario), final_state(dump))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return False
    return g.goal_met and not g.changed_outside_allowed


def _peak_request_bytes(events: Sequence[Event], blobs: BlobStore) -> int:
    sizes = []
    for e in events:
        if e.kind == kinds.MODEL_REQUEST and "request" in e.blobs:
            try:
                sizes.append(len(blobs.get(e.blobs["request"])))
            except OSError:
                continue  # an unreadable blob has no size
    return max(sizes, default=0)


def _wall_s(events: Sequence[Event]) -> float | None:
    end = next((e for e in events if e.kind == kinds.RUN_FINISHED), None)
    if end is None:
        return None
    try:
        return round((datetime.fromisoformat(end.ts) - datetime.fromisoformat(events[0].ts)).total_seconds(), 3)
    except (TypeError, ValueError):
        return None


def _at(e: Event) -> tuple[str | None, Any]:
    """A model call's key: (step_id, call_id), never call_id alone (Ollama reuses call_0)."""
    return e.step_id, e.payload.get("call_id")


def metrics_for(run_dir: Path, task: GoldenTask) -> RunMetrics:
    events, blobs = _load(run_dir)
    offers: dict[str | None, frozenset[str]] = {}
    invalid = {_at(e) for e in events if e.kind == kinds.DECISION_MADE and e.payload.get("effective") == "Deny"
               and e.payload.get("reason") in INVALID_ARGS and e.payload.get("call_id") is not None}
    results = {_at(e): e.payload for e in events
               if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose", "model_call") == "model_call"}
    n = valid = exact = wrong_valid = unoffered = wrong_entity = repeats = 0
    failed: set[tuple[Any, Any]] = set()
    first_offered_match: bool | None = None
    for e in events:
        p = e.payload
        if e.kind != kinds.TOOL_PROPOSED or p.get("name") in CORE_BLOCK:
            continue
        n += 1
        name, args = p["name"], p.get("args")
        if e.step_id not in offers:
            offers[e.step_id] = offered(events, e.step_id or "", blobs)
        is_offered = (p.get("name_as_called") or name) in offers[e.step_id]
        is_valid = isinstance(args, dict) and p.get("parse_error") is None and _at(e) not in invalid
        match = is_offered and is_valid and any(_matches(w, name, args) for w in task.expected_calls)
        key = (name, p.get("args_hash")) if p.get("args_hash") is not None else (name, e.seq)  # no hash: never a repeat
        repeats += key in failed
        if results.get(_at(e), {}).get("is_error"):
            failed.add(key)
        valid += is_valid
        exact += match
        unoffered += not is_offered
        wrong_valid += is_offered and is_valid and not match
        wrong_entity += is_offered and any(_wrong_entity(w, name, args) for w in task.expected_calls)
        if is_offered and first_offered_match is None:
            first_offered_match = match
    responses = [e.payload for e in events if e.kind == kinds.MODEL_RESPONSE]
    rated = [r for r in responses if r.get("phase") in RATED_PHASES]
    parsed = [r["parse"] for r in responses if isinstance(r.get("parse"), str)]
    if task.kind == "state":  # F1: a dispatched call of a tool the step did not offer voids the success
        success = _state_success(events, task) and unoffered == 0
    elif not task.needs_tool:
        success = n == 0
    else:
        success = bool(first_offered_match)
    first = next((e.step_id for e in events if e.kind == kinds.CONTEXT_RENDERED and e.step_id is not None), None)
    step1 = offered(events, first, blobs) if first is not None else frozenset()
    return RunMetrics(
        success=success, proposals=n, arg_validity=_rate(valid, n), exec_accuracy=_rate(exact, n),
        wrong_but_valid=_rate(wrong_valid, n), unoffered=unoffered,
        abstention_accuracy=(n == 0) if not task.needs_tool else None,
        omission_rate=_rate(sum(r.get("omission") is True for r in rated), len(rated)),
        strict_parse_rate=_rate(parsed.count("strict"), len(parsed)),
        recovered_parse_rate=_rate(parsed.count("recovered"), len(parsed)),
        completeness_at_k=completeness(_canonical(step1, events), task.required_tools), wrong_entity=wrong_entity,
        deferrals=_deferrals(events, blobs), repeat_after_failure=repeats,
        failure_volume=sum(bool(r.get("is_error")) for r in results.values()),
        tokens=sum(int((r.get("usage") or {}).get("input", 0)) + int((r.get("usage") or {}).get("output", 0))
                   for r in responses),
        thinking_tokens=sum(int(r.get("thinking_tokens") or 0) for r in responses),
        answer_tokens=sum(int(r.get("answer_tokens") or 0) for r in responses),
        model_calls=len(responses), peak_request_bytes=_peak_request_bytes(events, blobs),
        peak_input_tokens=max((int((r.get("usage") or {}).get("input", 0)) for r in responses), default=0),
        wall_s=_wall_s(events))


# --- the completeness sweep (D7, F25)

def _bundle_hash(events: Iterable[Event]) -> str | None:
    for e in events:
        if e.kind == kinds.RUN_STARTED:
            try:
                return e.payload["fingerprint"]["config"]["port"]["manifest_bundle_hash"]
            except (KeyError, TypeError):
                return None
    return None


def _catalogue(events: Sequence[Event]) -> tuple[CatalogueEntry, ...]:
    """The tools the run's startup listings made visible, with the shipped manifests' category and closure: what
    `expose` chooses from. A tool is visible when its pin is ok and nothing hides it (D26)."""
    manifests = load_manifests(MANIFEST_ROOT)
    visible: dict[str, tuple[str, str]] = {}
    for e in events:
        if e.kind == kinds.TOOLS_LISTED and e.step_id is None:
            for row in e.payload.get("tools", []):
                m = manifests.get((e.payload["server"], row["name"]))
                if m is not None and m.model_visible and row.get("pin_status") == "ok" \
                        and not row.get("unenforced") and not row.get("awaiting_proof"):
                    visible[row["name"]] = (e.payload["server"], row["name"])
    out = []
    for name, key in sorted(visible.items()):
        m = manifests[key]
        out.append(CatalogueEntry(name, m.category, m.risk, tuple(c for c in m.exposure_closure if c in visible), "", ""))
    return tuple(out)


def _canonical(names: Iterable[str], events: Sequence[Event]) -> frozenset[str]:
    """Shown names mapped to canonical tool names, by the alias map the run's overlay profile gave (D14): exposure
    lists what the model saw, `required_tools` names the catalogue's own."""
    try:
        profile = next(e.payload["fingerprint"]["config"]["port"].get("overlay_profile")
                       for e in events if e.kind == kinds.RUN_STARTED)
    except (StopIteration, KeyError, TypeError, AttributeError):
        profile = None
    alias = {o.alias: tool for (_, tool), m in load_manifests(MANIFEST_ROOT).items()
             if m.model_visible and profile and (o := m.description_overlays.get(profile)) and o.alias}
    return frozenset(alias.get(n, n) for n in names)


def completeness_sweep(run_dirs: Sequence[Path], tasks: Sequence[GoldenTask], ks: Iterable[int], *,
                       bundle_hash: str) -> dict[int, float]:
    """Mean completeness over the runs at each k, re-deriving each run's step-1 exposure from the categories it logged
    (D7: the same logs, a different exposure_k). `tasks` pairs with `run_dirs` by position: a run's log records no golden
    task id (its `input.received` holds the prompt text, which a runner may wrap), so the order is the contract. A run whose
    manifest_bundle_hash is not `bundle_hash` is refused: its categories mean other tools (F25). A run that chose no
    category (arms A and C, which expose everything) keeps the exposure it logged at every k."""
    if len(run_dirs) != len(tasks):
        raise StudyError(f"one task per run: {len(run_dirs)} runs, {len(tasks)} tasks")
    runs = []
    for run_dir, task in zip(run_dirs, tasks, strict=True):
        events, blobs = _load(run_dir)
        if (got := _bundle_hash(events)) != bundle_hash:
            raise StudyError(f"{run_dir}: manifest_bundle_hash {got} is not the expected {bundle_hash}")
        first = next((e.step_id for e in events if e.kind == kinds.CONTEXT_RENDERED and e.step_id is not None), None)
        answer = next((e.payload.get("categories") for e in events if e.kind == kinds.MODEL_RESPONSE
                       and e.step_id == first and e.payload.get("phase") == "category"), None)
        runs.append((task, answer, completeness(_canonical(offered(events, first, blobs) if first else (), events), task.required_tools),
                     _catalogue(events)))
    out: dict[int, float] = {}
    for k in ks:
        scores = [completeness(expose(cat, tuple(answer), k=k).tools, task.required_tools) if answer is not None else fixed
                  for task, answer, fixed, cat in runs]
        out[k] = sum(scores) / len(scores) if scores else 1.0
    return out

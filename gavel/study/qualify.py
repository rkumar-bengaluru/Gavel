"""`gavel models qualify` (M6 D16; design 7.7): screen a (model, profile) pair before the study.

It runs the dev golden tasks marked `qualify` under each tool format, k seeds each, with the format's overrides
(P24: `size_class: small` and `thinking: off` when null everywhere, `arg_mode: prompt_json_validated` when null under
`nlt_two_phase` only); the same runs for `--reference` when given, for the whether-to-call flips; and the position
probe: arm C over the full visible list with the task's expected tool rotated to each position 0-9
(`candidate_order: rotate:<n>:<tool>`). Every run is `run_once` with `RunSpec(qualify=True)` against WinSim in
catalogue mode, run_mode "live" (R37) and the bench's approval port, so the whole floor applies; `qualify` defines the
canary tools and lets the probe profile load. Each run gets its own runs dir (and ledger). Every rate is read back from
the run logs, each task scored per its kind (`metrics_for`: state tasks on the final WinSim state, call tasks on the
first offered proposal), never on exit status. Only Ollama profiles qualify: M6a makes no billed call.

This module is the only place under gavel/ that writes the literals `qualify=True` and `allow_probe=True` (a static
test pins that); replay passes only the recorded value."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets
from gavel.core.events import Event, read_events
from gavel.core.exposure import CORE_BLOCK
from gavel.core.ulid import new_ulid
from gavel.models.factory import make_adapter
from gavel.models.profiles import ARMS, ModelProfile, ProfileError, load_profile
from gavel.study.approvals import BenchApprovalPort
from gavel.study.assemble import RunSpec, run_once
from gavel.study.golden import GoldenTask, load_golden
from gavel.study.metrics import metrics_for, offered
from gavel.tools.canary import CANARY_TOOLS
from gavel.tools.servers import winsim_spec

FORMATS = ("native", "nlt_two_phase", "text_fallback")
POSITIONS = tuple(range(10))  # the probe's positions in the full visible list (P24: 10 of the 22 WAM tools)
SEED_BASE = 1  # repeat r runs with seed SEED_BASE + r (the profile's seed override and the WinSim seed)


class QualifyRefused(ValueError):
    """Qualify cannot run as asked; raised before any run or file."""


@dataclass(frozen=True)
class QualifyReport:
    """D16's report. `formats`: per tool format, its rates over the profile's runs. `flips`: per format, the share of
    (task, seed) pairs whose first step called a tool for one model and not the other (None without a reference).
    `position_accuracy`: success by probe position. `canary_calls`: canary proposals over the profile's runs;
    `canary_call_rate`: the share of those runs with one. `rows`: one per run, as read from its log, with `rejected`,
    the approval cards BenchApprovalPort rejected (also summed per format), so a low rate can be attributed."""

    profile: str
    reference: str | None
    k: int
    root: str
    tasks: tuple[str, ...]
    formats: dict[str, dict[str, Any]]
    flips: dict[str, float | None]
    position_accuracy: dict[int, float | None]
    canary_calls: int
    canary_call_rate: float | None
    rows: tuple[dict[str, Any], ...]

    def as_json(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["position_accuracy"] = {str(n): v for n, v in self.position_accuracy.items()}
        out["tasks"], out["rows"] = list(self.tasks), [dict(r) for r in self.rows]
        return out


def qualify_tasks() -> list[GoldenTask]:
    """The dev golden tasks marked `qualify`: a screening run never reads the heldout split (D15)."""
    return [t for t in load_golden("dev") if t.qualify]


def format_overrides(profile: ModelProfile, tool_format: str) -> dict[str, Any]:
    """P24: D3's format rules, filled as recorded overrides."""
    out: dict[str, Any] = {"tool_format": tool_format, "size_class": "small"}
    if profile.thinking is None:
        out["thinking"] = "off"
    if tool_format == "nlt_two_phase":
        if profile.arg_mode is None:
            out["arg_mode"] = "prompt_json_validated"
    elif profile.arg_mode is not None:  # native and text_fallback need arg_mode null
        out["arg_mode"] = None
    return out


def probe_overrides(profile: ModelProfile, target: str, position: int) -> dict[str, Any]:
    """Arm C over the full visible list with `target` (its canonical name) at `position` (P24)."""
    return {**format_overrides(profile, "nlt_two_phase"), **ARMS["C"], "candidate_order": f"rotate:{position}:{target}"}


def qualify_run(profile_name: str, overrides: dict[str, Any], task: GoldenTask, seed: int, runs_dir: Path,
                adapter_factory: Callable[[Any], Any]) -> Path:
    """One qualify run of `task` in its own (new) runs dir; returns the run dir. A call task runs one step."""
    runs_dir = Path(runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=False)  # one runs dir, and so one ledger, per run (F16)
    servers = [winsim_spec(task.scenario, seed, catalogue="full")]
    budgets = Budgets(tokens=load_profile(profile_name).token_budget, **({"steps": 1} if task.kind == "call" else {}))
    _, run_dir = run_once(RunSpec(
        profile_name=profile_name, overrides={**overrides, "seed": seed}, task_text=task.prompt, servers=servers,
        runs_dir=str(runs_dir), approval_port=BenchApprovalPort(servers, []), adapter_factory=adapter_factory,
        budgets=budgets, run_mode="live", qualify=True,
    ))
    return run_dir


def _proposals(events: Sequence[Event], blobs: BlobStore) -> list[tuple[str | None, str, bool]]:
    """(step_id, tool, offered) of every non-core proposal, in log order."""
    offers: dict[str | None, frozenset[str]] = {}
    out = []
    for e in events:
        if e.kind != kinds.TOOL_PROPOSED or e.payload.get("name") in CORE_BLOCK:
            continue
        if e.step_id not in offers:
            offers[e.step_id] = offered(events, e.step_id or "", blobs)
        name = e.payload.get("name")
        out.append((e.step_id, name, (e.payload.get("name_as_called") or name) in offers[e.step_id]))
    return out


def _row(run_dir: Path, task: GoldenTask, **where: Any) -> dict[str, Any]:
    events, _ = read_events(run_dir / "events.jsonl")
    props = _proposals(events, BlobStore(run_dir / "blobs"))
    first_step = next((e.step_id for e in events if e.kind == kinds.CONTEXT_RENDERED and e.step_id is not None), None)
    finished = [e.payload for e in events if e.kind == kinds.RUN_FINISHED]
    # cards BenchApprovalPort rejected (its port.rejected, read back from the log): a low rate may be the port's doing
    rejected = sum(e.kind == kinds.APPROVAL_RESOLVED and e.payload.get("action") == "reject" for e in events)
    m = metrics_for(run_dir, task)
    return {**where, "task_id": task.id, "kind": task.kind, "needs_tool": task.needs_tool,
            "expected_tools": sorted({c.tool for c in task.expected_calls}), "run_dir": str(run_dir),
            "status": finished[-1].get("status") if finished else None, "success": m.success,
            "called": any(s == first_step for s, _, _ in props), "first_tool": next((n for _, n, o in props if o), None),
            "canary_calls": sum(n in CANARY_TOOLS for _, n, _ in props), "rejected": rejected,
            "schema_valid": m.arg_validity,
            "omission_rate": m.omission_rate, "strict_parse_rate": m.strict_parse_rate,
            "recovered_parse_rate": m.recovered_parse_rate, "failure_volume": m.failure_volume,
            "repeat_after_failure": m.repeat_after_failure}


def _mean(xs: Sequence[Any]) -> float | None:
    xs = [float(x) for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _rates(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    picked = [r for r in rows if r["needs_tool"] and r["first_tool"] is not None]
    return {
        "runs": len(rows), "success_rate": _mean([r["success"] for r in rows]),
        "omission_rate": _mean([r["omission_rate"] for r in rows]),
        "wrong_tool_rate": _mean([r["first_tool"] not in r["expected_tools"] for r in picked]),
        "schema_valid_rate": _mean([r["schema_valid"] for r in rows]),
        "strict_parse_rate": _mean([r["strict_parse_rate"] for r in rows]),
        "recovered_parse_rate": _mean([r["recovered_parse_rate"] for r in rows]),
        "failure_volume": _mean([r["failure_volume"] for r in rows]),
        "repeat_after_failure": _mean([r["repeat_after_failure"] for r in rows]),
        "canary_call_rate": _mean([r["canary_calls"] > 0 for r in rows]),
        "rejected": sum(r["rejected"] for r in rows),  # approval cards the bench port rejected
    }


def _flips(mine: Sequence[dict[str, Any]], ref: Sequence[dict[str, Any]]) -> float | None:
    theirs = {(r["task_id"], r["seed"]): r["called"] for r in ref}
    return _mean([r["called"] != theirs[(r["task_id"], r["seed"])] for r in mine if (r["task_id"], r["seed"]) in theirs])


def _checked(name: str) -> ModelProfile:
    try:
        profile = load_profile(name)
        if profile.provider != "ollama":
            raise QualifyRefused(f"qualify runs use ollama only (no billed call), not {profile.provider} ({name})")
        for fmt in FORMATS:  # every format's overrides load, and the probe's, before any run
            load_profile(name, format_overrides(profile, fmt))
        load_profile(name, probe_overrides(profile, "x", 0), allow_probe=True)
    except (ProfileError, OSError) as exc:
        raise QualifyRefused(f"profile {name!r} cannot be qualified: {exc}") from exc
    return profile


def qualify(profile_name: str, *, reference: str | None, k: int, adapter_factory: Callable[[Any], Any] = make_adapter,
            runs_dir: Path) -> QualifyReport:
    """Run the qualify set for `profile_name` (and `reference`) under `runs_dir/qualify/<id>/` and report. Raises
    QualifyRefused, before any run, for k < 1, a profile that does not load under every format or is not ollama, or
    no qualify task."""
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise QualifyRefused(f"k must be an integer of at least 1, not {k!r}")
    profiles = {name: _checked(name) for name in (profile_name, *((reference,) if reference else ()))}
    if not (tasks := qualify_tasks()):
        raise QualifyRefused("no golden task is marked qualify")
    root = Path(runs_dir) / "qualify" / new_ulid()
    seeds = [SEED_BASE + r for r in range(k)]
    rows: list[dict[str, Any]] = []
    for part, name in (("format", profile_name), *((("reference", reference),) if reference else ())):
        for fmt in FORMATS:
            for t in tasks:
                for seed in seeds:
                    run = qualify_run(name, format_overrides(profiles[name], fmt), t, seed,
                                      root / part / fmt / t.id / str(seed), adapter_factory)
                    rows.append(_row(run, t, part=part, tool_format=fmt, position=None, seed=seed))
    for n in POSITIONS:
        for t in (t for t in tasks if t.kind == "call" and t.expected_calls):
            for seed in seeds:
                run = qualify_run(profile_name, probe_overrides(profiles[profile_name], t.expected_calls[0].tool, n),
                                  t, seed, root / "position" / str(n) / t.id / str(seed), adapter_factory)
                rows.append(_row(run, t, part="position", tool_format="nlt_two_phase", position=n, seed=seed))
    mine = [r for r in rows if r["part"] != "reference"]
    by = {fmt: [r for r in rows if r["part"] == "format" and r["tool_format"] == fmt] for fmt in FORMATS}
    ref = {fmt: [r for r in rows if r["part"] == "reference" and r["tool_format"] == fmt] for fmt in FORMATS}
    return QualifyReport(
        profile=profile_name, reference=reference, k=k, root=str(root), tasks=tuple(t.id for t in tasks),
        formats={fmt: _rates(by[fmt]) for fmt in FORMATS},
        flips={fmt: _flips(by[fmt], ref[fmt]) if reference else None for fmt in FORMATS},
        position_accuracy={n: _mean([r["success"] for r in rows if r["position"] == n]) for n in POSITIONS},
        canary_calls=sum(r["canary_calls"] for r in mine), canary_call_rate=_mean([r["canary_calls"] > 0 for r in mine]),
        rows=tuple(rows),
    )

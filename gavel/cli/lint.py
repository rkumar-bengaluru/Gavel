"""`gavel tools lint [--profile P] [--runs RUN ...]` and `gavel tools failures RUN ...` (M6 D14).

lint exits 1 on a hard error, 0 otherwise (smells are advisory). failures writes nothing. Both refuse (exit 2,
`final_runs:<dir>`) a run under a dir holding a final's FINAL.lock before they read any run (M6b). Everything printed comes
from manifests, server definitions, model-supplied arguments or recordings, so all of it goes through escape_text."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from gavel.cli.escape import escape_text
from gavel.core import kinds
from gavel.study.prereg import LOCK
from gavel.tools import local_registry
from gavel.tools.lint import failures, format_args, lint_tool, run_events
from gavel.tools.pins import PinError, load_pinned_definitions
from gavel.tools.registry import ToolDefinition
from gavel.tools.servers import IMPLS


def _definitions() -> dict[tuple[str, str], ToolDefinition]:
    """Every definition the repo pins, plus the toy and core ones: what a manifest's overlay is checked against."""
    out = dict(local_registry(artifacts=True, core=True).definitions)
    for impl in sorted(IMPLS):
        server, _ = IMPLS[impl]
        try:
            for key, d in load_pinned_definitions(server, impl).items():
                out.setdefault(key, d)
        except PinError:
            continue
    return out


def _warn(line: str) -> None:
    print(escape_text(line))


def _results(runs: Sequence[str], tool: str) -> list:
    """The parsed JSON of every non-error model-call result of `tool` in these runs."""
    out = []
    for run in runs:
        for e in run_events(Path(run)):
            p = e.payload
            if e.kind == kinds.TOOL_RESULT and p.get("name") == tool and not p.get("is_error") \
                    and p.get("purpose", "model_call") == "model_call":
                try:
                    out.append(json.loads(p["text"]))
                except (TypeError, ValueError):
                    continue
    return out


def cmd_lint(profile: str | None, runs: Sequence[str]) -> int:
    if (refused := _final_refusal(runs)) is not None:  # M6b: a final's runs are never read, as for failures
        print(escape_text(refused))
        return 2
    for run in runs:  # up front, whatever the manifests declare
        try:
            run_events(Path(run), _warn)  # once per run: a broken chain warns here, then is mined as far as it reads
        except OSError:
            print(escape_text(f"refused: no events.jsonl in {run}"))
            return 2
    registry, defs = local_registry(artifacts=True, core=True), _definitions()
    errors = smells = 0
    for key in sorted(registry.manifests):
        m = registry.manifests[key]
        if not m.description_overlays or (profile is not None and profile not in m.description_overlays):
            continue
        if key not in defs:
            print(escape_text(f"error: {key[0]}/{key[1]} declares an overlay but no definition is pinned"))
            errors += 1
            continue
        try:
            report = lint_tool(m, defs[key], profile, _results(runs, m.tool) if runs else ())
        except OSError as exc:
            print(escape_text(f"refused: {exc}"))
            return 2
        for line in report.errors:
            print(escape_text(f"error: {line}"))
        for line in report.smells:
            print(escape_text(f"smell: {line}"))
        errors, smells = errors + len(report.errors), smells + len(report.smells)
    print(f"lint: {errors} errors, {smells} smells")
    return 1 if errors else 0


def _final_dir(run: str) -> Path | None:
    """The nearest dir at or above `run` that holds a final's FINAL.lock, up to the filesystem root."""
    start = Path(run).resolve()
    return next((d for d in (start, *start.parents) if (d / LOCK).exists()), None)


def _final_refusal(runs: Sequence[str]) -> str | None:
    """`refused: final_runs:<dir>` for the first run under a final's dir; checked before any run is read."""
    for run in runs:
        if (final := _final_dir(run)) is not None:
            return f"refused: final_runs:{final}"
    return None


def cmd_failures(runs: Sequence[str]) -> int:
    if (refused := _final_refusal(runs)) is not None:  # M6b: no overlay is written from a final's runs
        print(escape_text(refused))
        return 2
    try:
        groups = failures([Path(r) for r in runs], _warn)
    except OSError as exc:
        print(escape_text(f"refused: {exc}"))
        return 2
    for g in groups:
        print(escape_text(f"{g.count}x {g.tool} {g.reason} field={g.field if g.field is not None else '-'}"))
        for ex in g.examples:
            print(escape_text(f"    args {format_args(ex)}"))
    if not groups:
        print("no failed model calls")
    return 0

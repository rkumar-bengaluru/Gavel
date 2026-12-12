"""Expected effects and the collateral diff (design 6.5; EffectMatch arXiv:2609.31301).

Pure functions over scope reads: resource -> fields (gavel/change/executor.py builds them from the probes). Every
list they return is sorted by path, "<resource>.<field>": it is logged, so its order is part of exact replay.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gavel.tools.manifest import Effect

# Fields not compared for collateral: `dependents` mirrors the dependents' own status, which their own scope rows
# carry (a force stop would otherwise flag the target's mirror of an expected effect).
_MIRRORS = frozenset({"dependents"})
_MISSING: Any = object()


def observe(scope_reads: dict[str, dict]) -> dict[str, dict]:
    """One observation: an independent copy of each resource's fields, by resource name."""
    return {res: copy.deepcopy(dict(scope_reads[res])) for res in sorted(scope_reads)}


def _get(obs: dict[str, dict], res: str, field: str) -> Any:
    row = obs.get(res)
    return row.get(field, _MISSING) if isinstance(row, dict) else _MISSING


def _shown(v: Any) -> Any:
    return None if v is _MISSING else v


def _entry(path: str, expected: Any, observed: Any) -> dict:
    return {"path": path, "expected": _shown(expected), "observed": _shown(observed)}


def _check(e: Effect, res: str, obs: dict[str, dict], before: dict[str, dict] | None) -> dict | None:
    """The diff entry when the effect does not hold, else None. `unchanged` needs `before`; a value missing from
    either side never holds (fail closed)."""
    path = f"{res}.{e.field}"
    got = _get(obs, res, e.field)
    if e.equals is not None:
        return None if got is not _MISSING and got == e.equals else _entry(path, e.equals, got)
    if e.absent:
        return None if res not in obs else _entry(path, "absent", got)
    if before is None:
        raise ValueError(f"{path}: `unchanged` is an invariant, not an expected effect")
    was = _get(before, res, e.field)
    return None if was is not _MISSING and got is not _MISSING and was == got else _entry(path, was, got)


def diff_expected(obs: dict[str, dict], expanded_effects: list[tuple[str, Effect]]) -> list[dict]:
    """{path, expected, observed} for every expected effect the observation does not show."""
    out: dict[str, dict] = {}
    for res, e in expanded_effects:
        entry = _check(e, res, obs, None)
        if entry is not None:
            out[entry["path"]] = entry
    return [out[p] for p in sorted(out)]


def collateral(
    before: dict[str, dict], after: dict[str, dict], expanded_effects: list[tuple[str, Effect]],
    invariants: list[tuple[str, Effect]],
) -> list[dict]:
    """Every field change in the snapshot scope that is not an expected effect, plus every invariant broken."""
    expected = {f"{res}.{e.field}" for res, e in expanded_effects}
    out: dict[str, dict] = {}
    for res, was in before.items():
        now = after.get(res)
        now = now if isinstance(now, dict) else {}
        for field in sorted((set(was) | set(now)) - _MIRRORS):
            path = f"{res}.{field}"
            b, a = was.get(field, _MISSING), now.get(field, _MISSING)
            if path not in expected and (b is _MISSING or a is _MISSING or b != a):
                out[path] = _entry(path, b, a)
    for res, e in invariants:
        entry = _check(e, res, after, before)
        if entry is not None:
            out[entry["path"]] = entry
    return [out[p] for p in sorted(out)]

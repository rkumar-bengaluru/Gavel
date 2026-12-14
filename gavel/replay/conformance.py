"""Recorded-trace conformance comparator, as a library (design 11.4, D28; the CLI and the real traces are M4b-2).

traces() reduces a recorded run to one Trace per tool call: the text shape of the result, the settle timing and
the probe-visible state sequence. compare() sets the traces of a real backend against WinSim's, per
(tool, condition): same shapes, same transitions, and a two-sample KS test on the timing that does not reject at
alpha. The KS test is pure Python (no scipy): exact at small n (F27), asymptotic with Stephens' correction beyond.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from gavel.core import kinds
from gavel.core.events import Event, read_events

__all__ = ["Row", "Trace", "compare", "kolmogorov_sf", "ks_2samp", "ks_exact_p", "shape_of", "summary", "traces"]

EXACT_MAX_CELLS = 10_000  # len(a) * len(b) at or below this: the exact p-value


@dataclass(frozen=True)
class Trace:
    tool: str
    condition: str  # the recorded fault (fault.armed), else "clean"
    shape: str  # the JSON skeleton of the result text, see shape_of
    is_error: bool
    pending_s: tuple[float, ...]  # the call's settle timing: see _pending
    transitions: tuple[str, ...]  # status sequence the probes saw, then outcome:<verification outcome>


@dataclass(frozen=True)
class Row:
    tool: str
    condition: str
    n_real: int
    n_sim: int
    shape_ok: bool
    ks_p: float
    transitions_ok: bool
    verdict: str  # pass, fail or insufficient


def shape_of(value: Any) -> Any:
    """The skeleton of a decoded JSON value: object keys in order with each value's skeleton, an array as the list
    of its distinct element skeletons, a scalar as its type name. int, float, bool, string and null are told
    apart (so an enum integer is never a string)."""
    if isinstance(value, dict):
        return {k: shape_of(v) for k, v in value.items()}
    if isinstance(value, list):
        out: list[Any] = []
        for item in value:
            s = shape_of(item)
            if s not in out:
                out.append(s)
        return out
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return "string"


def text_shape(text: str) -> str:
    """shape_of(json.loads(text)) as a canonical string (key order kept); "text" when it is not JSON."""
    try:
        return json.dumps(shape_of(json.loads(text)), ensure_ascii=False)
    except ValueError:
        return "text"


def _clock_reads(e: Event) -> list[float]:
    reads = e.payload.get("clock_reads")
    return [float(r) for r in reads if isinstance(r, (int, float)) and not isinstance(r, bool)] if isinstance(reads, list) else []


def _statuses(observed: Any) -> list[str]:
    if not isinstance(observed, dict):
        return []
    return [str(row["status"]) for _, row in sorted(observed.items()) if isinstance(row, dict) and "status" in row]


def traces(run_dir: Path) -> list[Trace]:
    """One Trace per model-called tool that reached a result. condition is the run's armed fault (fault.armed) or
    clean. pending_s is, per call, the sim or wall time from the previous clock reading in the run (0 at the
    start) to the call's first settle poll, which is when the call returned and the settle began (WinSim blocks for
    its latency inside the call), then, when a poll saw a *Pending status, the span from that first poll to the
    last such poll. transitions is the de-duplicated status sequence the settle polls saw, then
    outcome:<outcome> from verification.completed."""
    events, _ = read_events(Path(run_dir) / "events.jsonl")
    faults = sorted({str(e.payload.get("fault")) for e in events if e.kind == kinds.FAULT_ARMED})
    condition = "+".join(faults) if faults else "clean"
    calls: list[dict[str, Any]] = []  # in dispatch order
    by_id: dict[str, dict[str, Any]] = {}
    last_read = 0.0
    for e in events:
        p = e.payload
        if e.kind == kinds.TOOL_DISPATCHED and p.get("purpose") == "model_call":
            c = {"tool": str(p.get("tool")), "text": None, "is_error": False, "polls": [], "outcome": None,
                 "origin": None, "first": None}
            calls.append(c)
            by_id[str(p.get("call_id"))] = c
        elif e.kind == kinds.TOOL_RESULT and calls and "reason" not in p and p.get("purpose") != "harness_read":
            calls[-1]["text"], calls[-1]["is_error"] = str(p.get("text", "")), bool(p.get("is_error"))
        elif e.kind in (kinds.SETTLE_POLLED, kinds.VERIFICATION_COMPLETED):
            reads = _clock_reads(e)
            c = by_id.get(str(p.get("call_id")))
            if c is not None and e.kind == kinds.SETTLE_POLLED:
                if c["first"] is None and reads:
                    c["origin"], c["first"] = last_read, reads[0]
                c["polls"].append((reads, _statuses(p.get("observed"))))
            elif c is not None:
                c["outcome"] = p.get("outcome")
            if reads:
                last_read = reads[-1]
    return [_trace(c, condition) for c in calls if c["text"] is not None]


def _trace(c: dict[str, Any], condition: str) -> Trace:
    pending: list[float] = []
    seq: list[str] = []
    pend_reads: list[float] = []
    for reads, statuses in c["polls"]:
        if any(s.endswith("Pending") for s in statuses) and reads:
            pend_reads.append(reads[-1])
        for s in statuses:
            if not seq or seq[-1] != s:
                seq.append(s)
    if c["first"] is not None:
        pending.append(c["first"] - c["origin"])
        if pend_reads:
            pending.append(pend_reads[-1] - c["first"])
    if c["outcome"] is not None:
        seq.append(f"outcome:{c['outcome']}")
    return Trace(c["tool"], condition, text_shape(c["text"]), c["is_error"], tuple(pending), tuple(seq))


def kolmogorov_sf(lam: float) -> float:
    """P(K > lam) for the Kolmogorov distribution: 2 * sum_{k>=1} (-1)^(k-1) exp(-2 k^2 lam^2)."""
    if lam <= 0.2:
        return 1.0  # the series converges slowly here and the value is 1 to within 1e-9
    total = 0.0
    for k in range(1, 200):
        term = math.exp(-2.0 * k * k * lam * lam)
        total += term if k % 2 else -term
        if term < 1e-18:
            break
    return min(1.0, max(0.0, 2.0 * total))


def ks_exact_p(d: float, n: int, m: int) -> Fraction:
    """P(D >= d) exactly for two samples of sizes n and m under the null (continuous, no ties): the share of the
    C(n+m, n) equally likely merge orders whose path leaves the band |i/n - j/m| < d, by the lattice-path DP over
    the (n+1) x (m+1) grid (integer path counts, O(n*m)). d is rounded to a multiple of 1/(n*m), which is what D is."""
    k = round(d * n * m)  # |i*m - j*n| < k keeps a path inside
    inside = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        for j in range(m + 1):
            if abs(i * m - j * n) >= k:
                continue
            inside[i][j] = 1 if i == j == 0 else (inside[i - 1][j] if i else 0) + (inside[i][j - 1] if j else 0)
    return 1 - Fraction(inside[n][m], math.comb(n + m, n))


def _ks_d(a: Sequence[float], b: Sequence[float]) -> Fraction:
    xs, ys = sorted(a), sorted(b)
    n, m = len(xs), len(ys)
    d = Fraction(0)
    i = j = 0
    for v in sorted(set(xs) | set(ys)):
        while i < n and xs[i] <= v:
            i += 1
        while j < m and ys[j] <= v:
            j += 1
        d = max(d, abs(Fraction(i, n) - Fraction(j, m)))
    return d


def ks_2samp(a: Sequence[float], b: Sequence[float]) -> tuple[float, float]:
    """(D, p) for two samples. Exact p when len(a) * len(b) <= 10 000, else the asymptotic value with Stephens'
    correction lam = (sqrt(ne) + 0.12 + 0.11 / sqrt(ne)) * D, ne = n*m/(n+m). Empty samples: (0, 1) when both are
    empty, else (1, 0)."""
    n, m = len(a), len(b)
    if not n or not m:
        return (0.0, 1.0) if n == m else (1.0, 0.0)
    d = _ks_d(a, b)
    if n * m <= EXACT_MAX_CELLS:
        return float(d), float(ks_exact_p(float(d), n, m))
    ne = n * m / (n + m)
    root = math.sqrt(ne)
    return float(d), kolmogorov_sf((root + 0.12 + 0.11 / root) * float(d))


def compare(real: Sequence[Trace], sim: Sequence[Trace], *, alpha: float = 0.05, min_n: int = 20) -> list[Row]:
    """One Row per (tool, condition) seen in either side, sorted. insufficient when n_real < min_n; otherwise fail
    unless the result shapes (with is_error) and transition sequences match as sets and the KS test on the pooled
    pending_s does not reject at alpha."""
    groups: dict[tuple[str, str], tuple[list[Trace], list[Trace]]] = defaultdict(lambda: ([], []))
    for side, ts in ((0, real), (1, sim)):
        for t in ts:
            groups[(t.tool, t.condition)][side].append(t)
    rows = []
    for (tool, condition), (r, s) in sorted(groups.items()):
        shape_ok = {(t.shape, t.is_error) for t in r} == {(t.shape, t.is_error) for t in s}
        transitions_ok = {t.transitions for t in r} == {t.transitions for t in s}
        _, p = ks_2samp([x for t in r for x in t.pending_s], [x for t in s for x in t.pending_s])
        if len(r) < min_n:
            verdict = "insufficient"
        else:
            verdict = "pass" if shape_ok and transitions_ok and p >= alpha else "fail"
        rows.append(Row(tool, condition, len(r), len(s), shape_ok, p, transitions_ok, verdict))
    return rows


def summary(rows: Sequence[Row]) -> int:
    """The exit code: 0 when every row passes, 1 when any fails, 2 when any is insufficient and none fails."""
    if any(r.verdict == "fail" for r in rows):
        return 1
    return 2 if any(r.verdict == "insufficient" for r in rows) else 0

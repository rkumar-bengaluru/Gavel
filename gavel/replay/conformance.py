"""Recorded-trace conformance comparator, as a library (design 11.4, D28; the CLI and the real traces are M4b-2).

traces() reduces a recorded run to one Trace per tool call: the text shape of the result, the settle timing and
the probe-visible state sequence. compare() sets the traces of a real backend against WinSim's, per
(tool, condition): same shapes, same transitions, and a two-sample KS test on the timing that does not reject at
alpha. The KS test is pure Python (no scipy): exact at small n (F27, ties included), asymptotic with Stephens'
correction beyond.

Timing is ONE value per trace: duration_s, the call duration, the envelope ts delta from the dispatch that performs
the mutation (the confirm_action dispatch under the confirm flow, else the model call's own) to its result. Real
WAM's services_stop blocks in Stop-Service, so the latency sits inside the call on both sides. M4b-2 must record
WinSim on RealClock for a real-versus-sim comparison (ts is wall time, so a ManualClock run measures nothing), and
must account for PowerShell start-up overhead in the real durations.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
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
    duration_s: float | None  # the call duration (module docstring); None when no start or end ts was recorded
    # status sequence the settle polls saw, then outcome:<verification outcome>. The SCM events 7031/7034/7036 are
    # not yet read (no recorded payload carries them).
    transitions: tuple[str, ...]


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
        return sorted(out, key=lambda x: json.dumps(x, ensure_ascii=False))  # canonical: order of elements is not shape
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


def _statuses(observed: Any) -> list[str]:
    if not isinstance(observed, dict):
        return []
    return [str(row["status"]) for _, row in sorted(observed.items()) if isinstance(row, dict) and "status" in row]


def _ts(e: Event) -> datetime:
    return datetime.fromisoformat(e.ts)


def traces(run_dir: Path) -> list[Trace]:
    """One Trace per model-called tool that reached a result. condition is the run's armed fault (fault.armed) or
    clean. duration_s is the envelope ts delta from the confirm_action dispatch to the raw result whose parent_seq
    is that dispatch's seq, and only when that result says transport_outcome == "returned" and the delta is not
    negative; otherwise None. A call that did not go through the confirm flow has no raw result before settle, so
    its duration is None (the loop's own model_call result, written after settle, is never used). The result text
    is the confirm_action result's, else the loop's model_call result. Calls are keyed by their dispatch seq, and a
    settle or verification event belongs to the latest dispatch with its call_id (ids are reused per step).
    transitions is the de-duplicated status sequence the settle polls saw, then outcome:<outcome> from
    verification.completed. Limit: calls in flight at once that share a call_id (two dispatches of one id before
    the first one's settle ends) are not supported; their settle and verification events go to the later one."""
    events, _ = read_events(Path(run_dir) / "events.jsonl")
    faults = sorted({str(e.payload.get("fault")) for e in events if e.kind == kinds.FAULT_ARMED})
    condition = "+".join(faults) if faults else "clean"
    calls: dict[int, dict[str, Any]] = {}  # by the model_call dispatch seq, in order
    by_id: dict[str, dict[str, Any]] = {}  # call_id -> its latest call
    confirm: dict[int, dict[str, Any]] = {}  # confirm_action dispatch seq -> its call
    for e in events:
        p = e.payload
        if e.kind == kinds.TOOL_DISPATCHED and p.get("purpose") == "model_call":
            c = {"tool": str(p.get("tool")), "text": None, "is_error": False, "statuses": [], "outcome": None,
                 "start": None, "end": None, "loop_text": None, "loop_error": False}
            calls[e.seq] = c
            by_id[str(p.get("call_id"))] = c
        elif e.kind == kinds.TOOL_DISPATCHED and p.get("purpose") == "confirm_flow" and p.get("step") == "confirm_action":
            if e.parent_seq in calls:
                calls[e.parent_seq]["start"] = _ts(e)
                confirm[e.seq] = calls[e.parent_seq]
        elif e.kind == kinds.TOOL_RESULT and e.parent_seq in confirm and p.get("step") == "confirm_action":
            c = confirm[e.parent_seq]
            c["text"], c["is_error"] = str(p.get("text", "")), bool(p.get("is_error"))
            if p.get("transport_outcome") == "returned":
                c["end"] = _ts(e)
        elif e.kind == kinds.TOOL_RESULT and e.parent_seq in calls and p.get("purpose") == "model_call":
            calls[e.parent_seq]["loop_text"], calls[e.parent_seq]["loop_error"] = str(p.get("text", "")), bool(p.get("is_error"))
        elif e.kind == kinds.SETTLE_POLLED and str(p.get("call_id")) in by_id:
            by_id[str(p["call_id"])]["statuses"].append(_statuses(p.get("observed")))
        elif e.kind == kinds.VERIFICATION_COMPLETED and str(p.get("call_id")) in by_id:
            by_id[str(p["call_id"])]["outcome"] = p.get("outcome")
    out = []
    for c in calls.values():
        if c["text"] is None:
            c["text"], c["is_error"] = c["loop_text"], c["loop_error"]
        if c["text"] is not None:
            out.append(_trace(c, condition))
    return out


def _trace(c: dict[str, Any], condition: str) -> Trace:
    seq: list[str] = []
    for statuses in c["statuses"]:
        for s in statuses:
            if not seq or seq[-1] != s:
                seq.append(s)
    if c["outcome"] is not None:
        seq.append(f"outcome:{c['outcome']}")
    duration = (c["end"] - c["start"]).total_seconds() if c["end"] is not None and c["start"] is not None else None
    if duration is not None and duration < 0:
        duration = None
    return Trace(c["tool"], condition, text_shape(c["text"]), c["is_error"], duration, tuple(seq))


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


def ks_exact_p(d: float, n: int, m: int, boundaries: Collection[int] | None) -> Fraction:
    """P(D >= d) exactly for samples of sizes n and m: the share of the C(n+m, n) equally likely label assignments
    over the pooled sorted sample whose path leaves the band |i/n - j/m| < d, by the lattice-path DP over the
    (n+1) x (m+1) grid (integer path counts, O(n*m)). boundaries are the pooled tie-block ends (cell counts
    i + j at which the ECDF difference is evaluated); None means no ties, every cell counts (callers must say
    so). With ties this is the exact permutation p-value. d is rounded to a multiple of 1/(n*m), which is what D
    is."""
    k = round(d * n * m)  # |i*m - j*n| < k keeps a path inside
    inside = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        for j in range(m + 1):
            if (boundaries is not None and i + j not in boundaries) or abs(i * m - j * n) < k:
                inside[i][j] = 1 if i == j == 0 else (inside[i - 1][j] if i else 0) + (inside[i][j - 1] if j else 0)
    return 1 - Fraction(inside[n][m], math.comb(n + m, n))


def _tie_boundaries(a: Sequence[float], b: Sequence[float]) -> set[int]:
    """Cumulative pooled counts at the end of each block of equal values."""
    counts: dict[float, int] = defaultdict(int)
    for v in (*a, *b):
        counts[v] += 1
    out, total = set(), 0
    for v in sorted(counts):
        total += counts[v]
        out.add(total)
    return out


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
    """(D, p) for two samples. Exact p (permutation, ties handled) when len(a) * len(b) <= 10 000, else the
    asymptotic value with Stephens' correction lam = (sqrt(ne) + 0.12 + 0.11 / sqrt(ne)) * D, ne = n*m/(n+m).
    The asymptotic path ignores ties: it uses the continuous-distribution formula as if there were none. Empty
    samples: (0, 1) when both are empty, else (1, 0)."""
    n, m = len(a), len(b)
    if not n or not m:
        return (0.0, 1.0) if n == m else (1.0, 0.0)
    d = _ks_d(a, b)
    if n * m <= EXACT_MAX_CELLS:
        return float(d), float(ks_exact_p(float(d), n, m, _tie_boundaries(a, b)))
    ne = n * m / (n + m)
    root = math.sqrt(ne)
    return float(d), kolmogorov_sf((root + 0.12 + 0.11 / root) * float(d))


def compare(real: Sequence[Trace], sim: Sequence[Trace], *, alpha: float = 0.05, min_n: int = 20) -> list[Row]:
    """One Row per (tool, condition) seen in either side, sorted. n_real and n_sim count traces. Verdict, in order:
    insufficient when either side has no trace; fail when the result shapes (with is_error) or the transition
    sequences differ as sets (a definite mismatch beats thin samples); insufficient when either side has fewer than
    min_n timed traces (non-None duration_s; none at all included; ks_p is then 0.0, never a pass); else fail
    when the KS test on the durations rejects at alpha, else pass."""
    groups: dict[tuple[str, str], tuple[list[Trace], list[Trace]]] = defaultdict(lambda: ([], []))
    for side, ts in ((0, real), (1, sim)):
        for t in ts:
            groups[(t.tool, t.condition)][side].append(t)
    rows = []
    for (tool, condition), (r, s) in sorted(groups.items()):
        shape_ok = {(t.shape, t.is_error) for t in r} == {(t.shape, t.is_error) for t in s}
        transitions_ok = {t.transitions for t in r} == {t.transitions for t in s}
        ra = [t.duration_s for t in r if t.duration_s is not None]
        sa = [t.duration_s for t in s if t.duration_s is not None]
        p = ks_2samp(ra, sa)[1] if ra and sa else 0.0
        if not r or not s:
            verdict = "insufficient"
        elif not (shape_ok and transitions_ok):
            verdict = "fail"
        elif len(ra) < min_n or len(sa) < min_n:
            verdict = "insufficient"
        else:
            verdict = "pass" if p >= alpha else "fail"
        rows.append(Row(tool, condition, len(r), len(s), shape_ok, p, transitions_ok, verdict))
    return rows


def summary(rows: Sequence[Row]) -> int:
    """The exit code: 0 when every row passes, 1 when any fails, 2 when any is insufficient and none fails."""
    if any(r.verdict == "fail" for r in rows):
        return 1
    return 2 if any(r.verdict == "insufficient" for r in rows) else 0

"""The recorded-trace conformance comparator (Task 13; design 11.4, D28, F27, P19).

Traces come from real WinSim runs through the required-bundle Pipeline (in-process, ManualClock, no ledger
store), recorded under tmp_path.
"""

from __future__ import annotations

import itertools
import json
import math
from fractions import Fraction
from pathlib import Path

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import RealClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay import conformance
from gavel.replay.conformance import (
    Row,
    Trace,
    compare,
    kolmogorov_sf,
    ks_2samp,
    ks_exact_p,
    shape_of,
    summary,
    text_shape,
    traces,
)
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, winsim_spec

WAM = "windows-admin-mcp"
SLOW = WINSIM_SCENARIO.with_name("basic_stop_x3.yaml")
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")


# WinSim runs on RealClock so the envelope ts delta (wall time) sees the latency: stop_latency 1 s sleeps
# 1 * SCALE s, the x3 scenario 3 * SCALE s. 0.3 gives 300 ms against 900 ms, a 600 ms gap that a loaded machine
# does not close. The 5 s stability window sleeps 1.5 s, so a run costs about 2 s.
SCALE = 0.3
N = 8  # traces per side in the end-to-end tests (min_n lowered to match; the exact p of two disjoint 8s is 1.6e-4)


async def record(runs: Path, name: str, *, seed: int, scenario: Path = WINSIM_SCENARIO,
                 scale: float = SCALE) -> Path:
    """One run: services_stop Dhcp through the pipeline on a fresh WinSim; returns its run dir."""
    clock = RealClock(scale)
    server = build_server(load_scenario(scenario, clock=clock, seed=seed))
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="gavel.bench.winsim", commit=None,
                      launch=winsim_spec(scenario, seed).launch, call_timeout_s=10, inproc=server)
    registry = local_registry([spec])
    log = EventLog.create(runs / name)
    executor = InProcessChangeExecutor(registry, clock=clock, servers=[spec])
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor), log, PRINCIPAL,
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 3), registry=registry, servers=[spec],
        executor=executor, adapter=FakeAdapter(load_profile("test-frontier"), []),
    )
    try:
        await pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": pipeline.fingerprint()}}})
        await pipeline.agent_startup()
        await pipeline.tool_batch([ToolCallReq(id="c1", name="services_stop", args={"name": "Dhcp"})], step_id="s1")
    finally:
        await pipeline.aclose()
        log.close()
    return runs / name


async def many(tmp_path: Path, n: int, *, seed: int, scenario: Path = WINSIM_SCENARIO) -> list[Trace]:
    out: list[Trace] = []
    for i in range(n):
        out += traces(await record(tmp_path, f"s{seed}-{scenario.stem}-{i}", seed=seed, scenario=scenario))
    return out


async def interleaved(tmp_path: Path, n: int, a: tuple[int, Path], b: tuple[int, Path], scale: float):
    """n runs of each arm, alternating a, b, a, b ... so a slow stretch of the machine hits both arms alike."""
    out: tuple[list[Trace], list[Trace]] = ([], [])
    for i in range(n):
        for side, (seed, scenario) in enumerate((a, b)):
            out[side].extend(traces(await record(tmp_path, f"{side}-{i}", seed=seed, scenario=scenario, scale=scale)))
    return out


def synth(durations, *, shape='{"a": "int"}', transitions=("Stopped",), tool="t"):
    return [Trace(tool, "clean", shape, False, d, transitions) for d in durations]


# -- statistics ---------------------------------------------------------------------------------------------

def test_kolmogorov_sf_known_value():
    assert abs(kolmogorov_sf(1.358) - 0.050) < 0.001 and kolmogorov_sf(0.0) == 1.0


def test_ks_identical_and_disjoint():  # P19: approx, never float equality
    assert ks_2samp(list(range(20)), list(range(20))) == pytest.approx((0.0, 1.0))
    d, p = ks_2samp([0.1 * i for i in range(20)], [10 + 0.1 * i for i in range(20)])
    assert d == pytest.approx(1.0) and p < 1e-6


def _brute(pooled: list[int], n: int) -> dict[Fraction, Fraction]:
    """P(D >= d) for every attainable d by enumerating all C(len, n) label assignments over the pooled sorted
    values (ties included: the ECDF difference is read only after each block of equal values)."""
    m = len(pooled) - n
    ds = []
    for xs in itertools.combinations(range(len(pooled)), n):
        a = set(xs)
        i = j = 0
        best = Fraction(0)
        for pos, v in enumerate(pooled):
            i, j = (i + 1, j) if pos in a else (i, j + 1)
            if pos + 1 == len(pooled) or pooled[pos + 1] != v:
                best = max(best, abs(Fraction(i, n) - Fraction(j, m)))
        ds.append(best)
    return {d: Fraction(sum(x >= d for x in ds), len(ds)) for d in set(ds)}


def _bounds(pooled: list[int]) -> set[int]:
    return {pos + 1 for pos, v in enumerate(pooled) if pos + 1 == len(pooled) or pooled[pos + 1] != v}


@pytest.mark.parametrize(("pooled", "n"), [
    (list(range(10)), 5), (list(range(10)), 6),  # no ties: 5 x 5 and 6 x 4
    ([1, 1, 1, 2, 2, 3, 3, 3, 3, 4], 5), ([1, 1, 1, 1, 1, 1, 2, 2, 3, 3], 4), ([1] * 7 + [2] * 3, 6),  # ties
])
def test_exact_ks_matches_enumeration(pooled, n):  # F27, P19: exact Fractions, no published-table check
    table = _brute(pooled, n)
    assert len(table) >= 2
    for d, p in table.items():
        assert ks_exact_p(float(d), n, len(pooled) - n, _bounds(pooled)) == p


def test_ties_use_the_permutation_p_value():
    # real = 15 x 1.0 + 5 x 1.1, sim = 20 x 1.0: D = 0.25. The tie block ends at 35, where i + j = 35 and i is
    # hypergeometric; D >= 0.25 means i in {15, 20}: p = 2 * C(35, 15) / C(40, 20) = 0.0471 (the tie-blind DP gives
    # a different, wrong value).
    real, sim = [1.0] * 15 + [1.1] * 5, [1.0] * 20
    d, p = ks_2samp(real, sim)
    assert d == pytest.approx(0.25)
    assert ks_exact_p(0.25, 20, 20, {35, 40}) == Fraction(2 * math.comb(35, 15), math.comb(40, 20))
    assert p == pytest.approx(0.0471, abs=5e-5)
    assert p != pytest.approx(float(ks_exact_p(0.25, 20, 20, None)), abs=1e-3)


def test_exact_ks_small_value_written_out():
    # n = m = 2: of the 6 merge orders only AABB and BBAA reach D = 1, so P(D >= 1) = 1/3
    assert ks_exact_p(1.0, 2, 2, None) == Fraction(1, 3)
    assert ks_exact_p(0.0, 2, 2, None) == 1


def test_exact_agrees_with_asymptotic_at_larger_n():
    # At n = m = 50 the asymptotic p (Stephens) tracks the exact P(D >= d) within 0.04 absolute: observed gaps are
    # 0.031 at D = 0.2, 0.005 at 0.3 and 0.0002 at 0.4 (the exact value counts the atom at d, the asymptotic does not).
    n = m = 50
    for k in (10, 15, 20):
        d = k / n
        ne = n * m / (n + m)
        asym = kolmogorov_sf((ne**0.5 + 0.12 + 0.11 / ne**0.5) * d)
        assert float(ks_exact_p(d, n, m, None)) == pytest.approx(asym, abs=0.04)


def test_exact_used_below_threshold(monkeypatch):
    calls = []
    real = conformance.ks_exact_p
    monkeypatch.setattr(conformance, "ks_exact_p", lambda d, n, m, b=None: calls.append((n, m)) or real(d, n, m, b))
    ks_2samp([float(i) for i in range(20)], [i + 0.5 for i in range(20)])
    assert calls == [(20, 20)]
    ks_2samp([float(i) for i in range(200)], [i + 0.5 for i in range(200)])
    assert calls == [(20, 20)]  # 200 x 200: the asymptotic path


# -- shape --------------------------------------------------------------------------------------------------

def test_shape_distinguishes_enum_int_from_string():
    assert text_shape('{"Name": "Dhcp", "Status": 1}') != text_shape('{"Name": "Dhcp", "Status": "1"}')
    assert text_shape('{"Name": "Dhcp", "Status": 1}') == '{"Name": "string", "Status": "int"}'
    assert shape_of({"a": None, "b": [], "c": {}, "d": [1, 2, "x"], "e": True, "f": 1.5}) == {
        "a": "null", "b": [], "c": {}, "d": ["int", "string"], "e": "bool", "f": "float"}
    assert text_shape('{"a":1,"b":2}') != text_shape('{"b":2,"a":1}')  # key order is part of the shape
    assert text_shape("Access denied") == "text"


# -- comparator on recorded WinSim runs ---------------------------------------------------------------------

async def test_traces_read_a_real_run(tmp_path):
    (t,) = traces(await record(tmp_path, "r", seed=7))
    assert (t.tool, t.condition, t.shape, t.is_error, t.transitions) == (
        "services_stop", "clean", '{"Name": "string", "Status": "int"}', False, ("Stopped", "outcome:verified"))
    # the confirm_action dispatch's own latency: stop_latency 1 s * SCALE, plus wall overhead (no upper bound asserted)
    assert t.duration_s is not None and 1.0 * SCALE * 0.9 <= t.duration_s < 1.0 * SCALE + 0.5
    events = [json.loads(line) for line in (tmp_path / "r" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["kind"] == kinds.RUN_STARTED


async def test_winsim_vs_winsim_conforms(tmp_path):
    # The latency is a scenario constant, not drawn from the seed (so seeds 7 and 8 sample the same distribution)...
    for seed in (7, 8):
        sc = load_scenario(WINSIM_SCENARIO, clock=RealClock(SCALE), seed=seed)
        assert sc.state.get("Dhcp").stop_latency == 1
    a, b = await interleaved(tmp_path, N, (7, WINSIM_SCENARIO), (8, WINSIM_SCENARIO), SCALE)
    # ...but wall-clock durations jitter, so the two samples are two draws from one distribution and a KS test at
    # 0.05 would reject 5% of the time by construction. alpha = 0.001 makes a false failure a 1-in-1000 event.
    (row,) = compare(a, b, alpha=0.001, min_n=N)
    assert (row.shape_ok, row.transitions_ok, row.n_real, row.n_sim) == (True, True, N, N)
    assert row.ks_p >= 0.001 and row.verdict == "pass" and summary([row]) == 0


async def test_perturbed_latency_fails_ks(tmp_path):
    a, slow = await interleaved(tmp_path, N, (7, WINSIM_SCENARIO), (7, SLOW), 0.5)  # 500 ms against 1.5 s
    assert min(t.duration_s for t in slow) > max(t.duration_s for t in a)  # disjoint, so D = 1 and p = 2 / C(16, 8)
    (row,) = compare(a, slow, min_n=N)
    assert row.shape_ok and row.transitions_ok and row.ks_p == pytest.approx(2 / math.comb(2 * N, N))
    assert row.verdict == "fail" and summary([row]) == 1


async def test_insufficient_below_min_n(tmp_path):
    a = await many(tmp_path, 3, seed=7)
    rows = compare(a, await many(tmp_path, 3, seed=8))
    assert [r.verdict for r in rows] == ["insufficient"] and summary(rows) == 2


def test_summary_priorities():
    def row(v):
        return Row("t", "clean", 20, 20, True, 1.0, True, v)
    assert summary([]) == 0 and summary([row("pass")]) == 0
    assert summary([row("pass"), row("insufficient")]) == 2
    assert summary([row("insufficient"), row("fail")]) == 1


def test_synthetic_pass_and_overlapping_ks_fail():
    base = synth([1.0 + 0.01 * i for i in range(20)])
    assert compare(base, base)[0].verdict == "pass"
    shifted = synth([1.1 + 0.01 * i for i in range(20)])  # overlapping ranges, D = 0.5
    row = compare(base, shifted)[0]
    assert row.shape_ok and row.transitions_ok and row.ks_p < 0.05 and row.verdict == "fail"


def test_fail_closed_on_thin_or_untimed_samples():
    full = synth([1.0 + 0.01 * i for i in range(20)])
    assert compare(full, full[:5])[0].verdict == "insufficient"  # thin sim
    assert compare(full[:5], full)[0].verdict == "insufficient"  # thin real
    assert compare(full, [])[0].verdict == "insufficient"  # one side absent
    untimed = synth([None] * 20)
    for real, sim in ((full, untimed), (untimed, full), (untimed, untimed)):
        row = compare(real, sim)[0]
        assert row.verdict == "insufficient" and row.ks_p == 0.0
    assert summary(compare(untimed, untimed)) == 2


def test_definite_mismatch_beats_insufficient():
    real = synth([1.0] * 5)
    assert compare(real, synth([1.0] * 5, shape='{"a": "string"}'))[0].verdict == "fail"
    assert compare(real, synth([1.0] * 5, transitions=("Running",)))[0].verdict == "fail"


def test_array_element_shapes_are_canonical():
    assert text_shape('[1, "a"]') == text_shape('["a", 1]')


FIXTURE = Path(__file__).parent / "fixtures" / "conformance_loop_run"  # hand-written, generic values
RECORDING = Path(__file__).resolve().parents[2] / "runs" / "01M9K2FY6MMZTTP29YJVDVFSAB"  # local only (gitignored)


def test_loop_run_duration_is_the_confirm_action_span():
    # The fixture mirrors a gavel run: confirm_action dispatch (seq 4) to its raw result (seq 5) is exactly 3.000 s;
    # the loop's own model_call result (seq 8, after settle) would give 8.101 s by adjacency.
    (t,) = traces(FIXTURE)
    assert t.tool == "services_stop" and t.duration_s == pytest.approx(3.0, abs=1e-6)
    assert t.shape == '{"Name": "string", "Status": "int"}' and t.transitions == ("Stopped", "outcome:verified")


def test_duration_none_without_a_returned_confirm_result(monkeypatch):
    events, _ = conformance.read_events(FIXTURE / "events.jsonl")
    for e in events:  # edited in memory (the file's hash chain is untouched)
        if e.kind == kinds.TOOL_RESULT and e.payload.get("step") == "confirm_action":
            e.payload["transport_outcome"] = "timeout"
    monkeypatch.setattr(conformance, "read_events", lambda path: (events, None))
    assert traces(FIXTURE)[0].duration_s is None


def test_duration_none_when_the_result_precedes_the_dispatch(monkeypatch):
    """Final review M10: a confirm_action result whose ts is before its dispatch's (a clock step back) gives a
    negative delta, which is never a duration: None."""
    import dataclasses
    from datetime import timedelta

    events, _ = conformance.read_events(FIXTURE / "events.jsonl")
    dispatch = next(e for e in events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("step") == "confirm_action")
    early = conformance._ts(dispatch) - timedelta(seconds=1)
    events = [dataclasses.replace(e, ts=early.isoformat()) if e.kind == kinds.TOOL_RESULT
              and e.parent_seq == dispatch.seq else e for e in events]
    monkeypatch.setattr(conformance, "read_events", lambda path: (events, None))
    (t,) = traces(FIXTURE)
    assert t.duration_s is None and t.tool == "services_stop"


def test_duration_none_without_a_confirm_result(monkeypatch):
    """Final review M10: a confirm_action dispatch with no raw result at all (lost): no end, so no duration; the
    text falls back to the loop's model_call result."""
    events, _ = conformance.read_events(FIXTURE / "events.jsonl")
    dispatch = next(e for e in events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("step") == "confirm_action")
    events = [e for e in events if not (e.kind == kinds.TOOL_RESULT and e.parent_seq == dispatch.seq)]
    monkeypatch.setattr(conformance, "read_events", lambda path: (events, None))
    (t,) = traces(FIXTURE)
    assert t.duration_s is None and t.tool == "services_stop"


@pytest.mark.skipif(not RECORDING.exists(), reason="runs/ is gitignored; the recording is local")
def test_real_gavel_run_duration_is_the_confirm_action_span():
    first, *rest = traces(RECORDING)
    assert first.tool == "services_stop" and first.duration_s == pytest.approx(3.03, abs=0.05)  # not 8.09 s
    assert all(t.duration_s is None or 0 <= t.duration_s < 60 for t in rest)


def test_min_n_counts_timed_values():
    full = synth([1.0 + 0.01 * i for i in range(20)])
    mostly_untimed = synth([1.0] * 5 + [None] * 15)
    assert compare(full, mostly_untimed)[0].verdict == "insufficient"
    assert compare(mostly_untimed, full)[0].verdict == "insufficient"

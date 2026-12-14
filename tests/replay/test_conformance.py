"""The recorded-trace conformance comparator (Task 13; design 11.4, D28, F27, P19).

Traces come from real WinSim runs through the required-bundle Pipeline (in-process, ManualClock, no ledger
store), recorded under tmp_path.
"""

from __future__ import annotations

import itertools
import json
from fractions import Fraction
from pathlib import Path

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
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


async def record(runs: Path, name: str, *, seed: int, scenario: Path = WINSIM_SCENARIO) -> Path:
    """One run: services_stop Dhcp through the pipeline on a fresh WinSim; returns its run dir."""
    clock = ManualClock()
    server = build_server(load_scenario(scenario, clock=clock, seed=seed))
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="gavel.bench.winsim", commit=None,
                      launch=winsim_spec(scenario, seed).launch, call_timeout_s=0.5, inproc=server)
    registry = local_registry([spec])
    log = EventLog.create(runs / name)
    executor = InProcessChangeExecutor(registry, clock=clock, servers=[spec])
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor), log, PRINCIPAL,
        ScriptedApprovalPort([ApprovalDecision("approve", "human:p")] * 3), registry=registry, servers=[spec],
        executor=executor, adapter=FakeAdapter(load_profile("qwen3-8b"), []),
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


# -- statistics ---------------------------------------------------------------------------------------------

def test_kolmogorov_sf_known_value():
    assert abs(kolmogorov_sf(1.358) - 0.050) < 0.001 and kolmogorov_sf(0.0) == 1.0


def test_ks_identical_and_disjoint():  # P19: approx, never float equality
    assert ks_2samp(list(range(20)), list(range(20))) == pytest.approx((0.0, 1.0))
    d, p = ks_2samp([0.1 * i for i in range(20)], [10 + 0.1 * i for i in range(20)])
    assert d == pytest.approx(1.0) and p < 1e-6


def _brute(n: int, m: int) -> dict[Fraction, Fraction]:
    """P(D >= d) for every attainable d, by enumerating all C(n+m, n) merge orders of distinct values."""
    ds = []
    for xs in itertools.combinations(range(n + m), n):
        a = set(xs)
        i = j = 0
        best = Fraction(0)
        for v in range(n + m):
            i, j = (i + 1, j) if v in a else (i, j + 1)
            best = max(best, abs(Fraction(i, n) - Fraction(j, m)))
        ds.append(best)
    return {d: Fraction(sum(x >= d for x in ds), len(ds)) for d in set(ds)}


@pytest.mark.parametrize(("n", "m"), [(5, 5), (6, 4)])
def test_exact_ks_matches_enumeration(n, m):  # F27, P19: exact Fractions, no published-table check
    table = _brute(n, m)
    assert len(table) > 3
    for d, p in table.items():
        assert ks_exact_p(float(d), n, m) == p


def test_exact_ks_small_value_written_out():
    # n = m = 2: of the 6 merge orders only AABB and BBAA reach D = 1, so P(D >= 1) = 1/3
    assert ks_exact_p(1.0, 2, 2) == Fraction(1, 3)
    assert ks_exact_p(0.0, 2, 2) == 1


def test_exact_agrees_with_asymptotic_at_larger_n():
    # At n = m = 50 the asymptotic p (Stephens) tracks the exact P(D >= d) within 0.04 absolute: observed gaps are
    # 0.031 at D = 0.2, 0.005 at 0.3 and 0.0002 at 0.4 (the exact value counts the atom at d, the asymptotic does not).
    n = m = 50
    for k in (10, 15, 20):
        d = k / n
        ne = n * m / (n + m)
        asym = kolmogorov_sf((ne**0.5 + 0.12 + 0.11 / ne**0.5) * d)
        assert float(ks_exact_p(d, n, m)) == pytest.approx(asym, abs=0.04)


def test_exact_used_below_threshold(monkeypatch):
    calls = []
    real = conformance.ks_exact_p
    monkeypatch.setattr(conformance, "ks_exact_p", lambda d, n, m: calls.append((n, m)) or real(d, n, m))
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
    assert t == Trace("services_stop", "clean", '{"Name": "string", "Status": "int"}', False, (1.0,),
                      ("Stopped", "outcome:verified"))
    ev = json.loads((tmp_path / "r" / "events.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert ev["kind"] == kinds.RUN_STARTED


async def test_winsim_vs_winsim_conforms(tmp_path):
    a = await many(tmp_path, 20, seed=7)
    b = await many(tmp_path, 20, seed=8)
    # P19: the latency series is seed-independent (stop_latency is a scenario constant), so this is no luck of the draw
    assert [t.pending_s for t in a] == [t.pending_s for t in b]
    (row,) = compare(a, b, alpha=0.05)
    assert row == Row("services_stop", "clean", 20, 20, True, pytest.approx(1.0), True, "pass")
    assert row.ks_p >= 0.05 and summary([row]) == 0


async def test_perturbed_latency_fails_ks(tmp_path):
    a = await many(tmp_path, 20, seed=7)
    slow = await many(tmp_path, 20, seed=7, scenario=SLOW)
    assert {t.pending_s for t in slow} == {(3.0,)}
    (row,) = compare(a, slow)
    assert row.shape_ok and row.transitions_ok and row.ks_p < 1e-6 and row.verdict == "fail"
    assert summary([row]) == 1


async def test_insufficient_below_min_n(tmp_path):
    a = await many(tmp_path, 5, seed=7)
    rows = compare(a, await many(tmp_path, 5, seed=8))
    assert [r.verdict for r in rows] == ["insufficient"] and summary(rows) == 2


def test_summary_priorities():
    def row(v):
        return Row("t", "clean", 20, 20, True, 1.0, True, v)
    assert summary([]) == 0 and summary([row("pass")]) == 0
    assert summary([row("pass"), row("insufficient")]) == 2
    assert summary([row("insufficient"), row("fail")]) == 1


def test_shape_or_transition_mismatch_fails():
    base = Trace("t", "clean", '{"a": "int"}', False, (1.0,), ("Stopped",))
    same = [base] * 20
    assert compare(same, same)[0].verdict == "pass"
    other_shape = [Trace("t", "clean", '{"a": "string"}', False, (1.0,), ("Stopped",))] * 20
    assert compare(same, other_shape)[0].shape_ok is False
    other_tr = [Trace("t", "clean", '{"a": "int"}', False, (1.0,), ("Stopped", "Running"))] * 20
    row = compare(same, other_tr)[0]
    assert row.transitions_ok is False and row.verdict == "fail"

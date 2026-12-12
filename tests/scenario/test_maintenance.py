"""The spooler maintenance scenario under six faults (Task 15b, D12): the M3b exit criterion in test form.

Each fault arms at slot 1 of its eligible calls. The run goes through the whole safe-change loop (snapshot,
rollback, settle/verify, the ledger and the confirm flow) in bench mode, is graded on its shutdown sim_state_dump,
and replays exactly with no server reachable. The D12 rows (EXPECTED, tests/scenario/rows.py) are binding: a failing
row is fixed in the code, never there.
"""

from __future__ import annotations

import time

import pytest

from gavel.core import kinds
from gavel.core.events import read_events, verify_log
from gavel.mcp.dispatch import McpTransport
from gavel.replay.exact import replay_exact
from scenario.harness import FAULTS, fake_model, human, run_scenario
from scenario.rows import check_row

_WALL: dict[str, float] = {}


@pytest.fixture(scope="module")
def wall_times() -> dict[str, float]:
    """Each test_scenario_under_fault run's wall time, by fault (summed by test_scenario_suite_is_fast)."""
    return _WALL


# --- the six rows (EXPECTED and the checker: tests/scenario/rows.py) ----------------------------------------


@pytest.mark.parametrize("fault", FAULTS)
def test_scenario_under_fault(tmp_path, fault, wall_times):
    t0 = time.monotonic()
    run_dir = run_scenario(tmp_path, fault, adapter=fake_model(), approvals=human())
    wall_times[fault] = time.monotonic() - t0
    check_row(run_dir, fault)


@pytest.mark.parametrize("fault", FAULTS)
def test_scenario_replays_exactly(tmp_path, fault, monkeypatch):
    run_dir = run_scenario(tmp_path, fault, adapter=fake_model(), approvals=human())
    rep = verify_log(run_dir / "events.jsonl")
    assert rep.status == "intact" and rep.sealed, rep

    async def refuse(*a, **kw):
        raise AssertionError("replay must not open an MCP server")

    monkeypatch.setattr(McpTransport, "open", refuse)
    report = replay_exact(run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


def test_lost_ack_late_note_reaches_the_model(tmp_path):
    """Render v2 end to end: the lost ack makes the stop an error the model sees, settle/verify then finds the
    change took effect, and the model's next request ends with the Gavel notes saying so (owner decision 1)."""
    adapter = fake_model()
    run_dir = run_scenario(tmp_path, "lost_ack", adapter=adapter, approvals=human())
    events, _ = read_events(run_dir / "events.jsonl")
    (stop,) = [e for e in events if e.kind == kinds.TOOL_RESULT and e.payload.get("name") == "services_stop"
               and e.payload.get("purpose") == "model_call"]
    assert (stop.step_id, stop.payload["call_id"]) == ("step-2", "t2")
    assert stop.payload["is_error"] is True and stop.payload["verification"] == "verified"
    late = ("Gavel note: your services_stop call (t2) returned an error, but Gavel checked the machine afterwards "
            "and the change took effect: service:Spooler status = Stopped; service:Fax status = Stopped; "
            "service:PrintNotify status = Stopped. It does not need to be repeated.")
    also = ("Gavel note: your services_stop call (t2) also changed: service:Fax status Running -> Stopped; "
            "service:PrintNotify status Running -> Stopped.")
    last = adapter.requests[2].messages[-1]  # step-3's request: the one right after the faulted stop
    assert (last.role, last.text) == ("user", late + "\n" + also)
    assert all("Gavel note" not in m.text for r in adapter.requests[:2] for m in r.messages)


def test_scenario_suite_is_fast(wall_times):
    """Ordered last: the six live runs above took under 30 s together (settle runs on the ManualClock; only the
    0.5 s transport timeouts are real). Re-runs nothing."""
    if set(wall_times) != set(FAULTS):
        pytest.skip("needs all six test_scenario_under_fault runs in this session")
    assert sum(wall_times.values()) < 30, wall_times

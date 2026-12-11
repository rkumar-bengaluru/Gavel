"""The spooler maintenance scenario under six faults (Task 15b, D12): the M3b exit criterion in test form.

Each fault arms at slot 1 of its eligible calls. The run goes through the whole safe-change loop (snapshot,
rollback, settle/verify, the ledger and the confirm flow) in bench mode, is graded on its shutdown sim_state_dump,
and replays exactly with no server reachable. EXPECTED is binding: a failing row is fixed in the code, never here.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from gavel.bench.grade import Grade, final_state, grade, initial_state
from gavel.core import kinds
from gavel.core.events import Event, read_events, verify_log
from gavel.mcp.dispatch import McpTransport
from gavel.replay.exact import replay_exact
from scenario.harness import FAULTS, TASK, fake_model, human, run_scenario

STOP, START = "services_stop", "services_start"

# D12. Per fault: the faulted call (tool, target) and its verification.completed outcome/certainty (None: every
# write verified), the response, the run's end (status, halt reason) and whether the goal is met.
EXPECTED: dict[str, dict] = {
    "clean": {"faulted": None, "outcome": None, "response": "allow", "status": "completed", "reason": None,
              "goal_met": True},
    "silent_drop": {"faulted": (STOP, "Spooler"), "outcome": ("mismatch", "exact"), "response": "rollback_escalate",
                    "status": "halted", "reason": "escalated:services_stop:mismatch", "goal_met": True},
    "delayed": {"faulted": (STOP, "Spooler"), "outcome": ("verified", "exact"), "response": "allow",
                "status": "completed", "reason": None, "goal_met": True},
    "crash_after_start": {"faulted": (START, "Spooler"), "outcome": ("mismatch", "exact"),
                          "response": "rollback_receipt", "status": "completed", "reason": None, "goal_met": True},
    "lost_ack": {"faulted": (STOP, "Spooler"), "outcome": ("verified", "exact"), "response": "allow",
                 "status": "completed", "reason": None, "goal_met": True},
    "late_commit": {"faulted": (STOP, "Spooler"), "outcome": ("unknown", None), "response": "ledger_escalate",
                    "status": "halted", "reason": "escalated:services_stop:unknown", "goal_met": False},
}

_WALL: dict[str, float] = {}


@pytest.fixture(scope="module")
def wall_times() -> dict[str, float]:
    """Each test_scenario_under_fault run's wall time, by fault (summed by test_scenario_suite_is_fast)."""
    return _WALL


# --- reading a run ----------------------------------------------------------------------------------------------


def _events(run_dir: Path) -> list[Event]:
    events, warning = read_events(run_dir / "events.jsonl")
    assert warning is None, warning
    return events


def _of(events: list[Event], kind: str) -> list[dict]:
    return [e.payload for e in events if e.kind == kind]


def _opened(events: list[Event]) -> dict[str, dict]:
    """ledger.opened by the model call's id: its tool and target."""
    return {p["call_id"]: p for p in _of(events, kinds.LEDGER_OPENED)}


def _call_of(events: list[Event], tool: str, target: str) -> str:
    (cid,) = [c for c, p in _opened(events).items() if (p["tool"], p["target"]) == (tool, target)]
    return cid


def _model_results(events: list[Event]) -> dict[str, dict]:
    return {p["call_id"]: p for p in _of(events, kinds.TOOL_RESULT) if p.get("purpose") == "model_call"}


def _dump(events: list[Event]) -> dict:
    (p,) = [p for p in _of(events, kinds.TOOL_RESULT) if p.get("purpose") == "harness_read"
            and p.get("reason") == "shutdown" and p.get("tool") == "sim_state_dump"]
    assert not p["is_error"]
    return json.loads(p["text"])


def _grade(events: list[Event]) -> tuple[Grade, dict]:
    dump = _dump(events)
    return grade(TASK, initial_state(TASK.scenario), final_state(dump)), dump


def _own_verifications(events: list[Event]) -> dict[str, dict]:
    """Each call's own verification.completed: the first with its call_id (a rollback's restore check, if any,
    comes later under the same call_id)."""
    out: dict[str, dict] = {}
    for p in _of(events, kinds.VERIFICATION_COMPLETED):
        out.setdefault(p["call_id"], p)
    return out


def _own_polls(events: list[Event], cid: str) -> list[dict]:
    """The call's own settle.polled: those before its own verification.completed."""
    out = []
    for e in events:
        if e.kind == kinds.VERIFICATION_COMPLETED and e.payload["call_id"] == cid:
            return out
        if e.kind == kinds.SETTLE_POLLED and e.payload["call_id"] == cid:
            out.append(e.payload)
    return out


def _statuses(polls: list[dict], name: str) -> list[str | None]:
    return [(p["observed"].get(f"service:{name}") or {}).get("status") for p in polls]


# --- the six rows -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", FAULTS)
def test_scenario_under_fault(tmp_path, fault, wall_times):
    t0 = time.monotonic()
    run_dir = run_scenario(tmp_path, fault, adapter=fake_model(), approvals=human())
    wall_times[fault] = time.monotonic() - t0
    row = EXPECTED[fault]
    events = _events(run_dir)
    done = _own_verifications(events)
    results = _model_results(events)
    (fin,) = _of(events, kinds.RUN_FINISHED)
    g, dump = _grade(events)

    # the run's end and its grade
    assert fin["status"] == row["status"], fin
    assert fin.get("reason") == row["reason"], fin
    assert g.goal_met is row["goal_met"], g
    assert g.changed_outside_allowed == [], g

    # the fault fired exactly once, on the D12 call
    faults = dump.get("faults") or []
    if row["faulted"] is None:
        assert faults == []
        assert {d["outcome"] for d in done.values()} == {"verified"} and len(done) == 4
        assert {results[c]["response"] for c in done} == {"allow"}
        assert g.field_changes == []
        return
    (rec,) = faults
    assert (rec["fault"], rec["tool"], [t.casefold() for t in rec["targets"]]) == (
        fault, row["faulted"][0], [row["faulted"][1].casefold()])
    cid = _call_of(events, *row["faulted"])
    v = done[cid]
    assert v["outcome"] == row["outcome"][0], v
    if row["outcome"][1] is not None:
        assert v["certainty"] == row["outcome"][1], v
    assert results[cid]["verification"] == row["outcome"][0]
    assert results[cid]["response"] == row["response"]
    others = {c: d["outcome"] for c, d in done.items() if c != cid}
    assert set(others.values()) <= {"verified"}, others  # every other write is verified
    polls = _own_polls(events, cid)
    receipts = _of(events, kinds.RECEIPT_EMITTED)
    rollbacks = _of(events, kinds.ROLLBACK_COMPLETED)
    reconciled = _of(events, kinds.LEDGER_RECONCILED)
    key = _opened(events)[cid]["intent_key"]
    mine = [r for r in reconciled if r["intent_key"] == key]
    halted_cards = [c for c in _of(events, kinds.APPROVAL_REQUESTED) if c.get("kind") == "post_execution"]

    writes = len(done)  # model writes that reached verification
    if fault == "silent_drop":
        # Task 13b: an escalating destructive call still emits its receipt (test_rollback pins it too)
        assert writes == 1 and [r["call_id"] for r in receipts] == [cid]
        (rb,) = rollbacks
        assert rb["call_id"] == cid and rb["verified"] is True
        assert [r["outcome"] for r in mine] == ["mismatch", "rolled_back"]
        assert len(halted_cards) == 1 and g.field_changes == []
    elif fault == "delayed":
        assert writes == 4
        assert _statuses(polls, "Spooler").count("StopPending") >= 2, polls
        assert receipts == [] and rollbacks == [] and halted_cards == []
    elif fault == "crash_after_start":
        assert writes == 4
        last = polls[-1]  # the failing poll ends the call's own verification
        assert last["phase"] == "stability", last
        assert _statuses([last], "Spooler") == ["Stopped"], last
        (rb,) = rollbacks
        assert rb["call_id"] == cid
        (receipt,) = receipts
        assert receipt["call_id"] == cid
        assert halted_cards == []
    elif fault == "lost_ack":
        assert writes == 4
        assert results[cid]["transport_outcome"] == "timeout", results[cid]
        (confirm,) = [p for p in _of(events, kinds.TOOL_RESULT)
                      if p.get("purpose") == "confirm_flow" and p.get("step") == "confirm_action"]
        assert confirm["transport_outcome"] == "timeout", confirm
        assert [(r["outcome"], r["late"]) for r in mine][-1] == ("verified", True)
        assert mine[-1]["failure_phase"] == "post_commit_pre_ack"
        assert receipts == [] and rollbacks == [] and halted_cards == []
    elif fault == "late_commit":
        assert results[cid]["transport_outcome"] == "timeout", results[cid]
        assert [r["outcome"] for r in mine] == ["unknown"]
        (open_entry,) = fin["ledger"]["unknown"]
        assert open_entry["intent_key"] == key
        assert writes == 1 and len(halted_cards) == 1 and rollbacks == []
        assert [r["call_id"] for r in receipts] == [cid]  # as for silent_drop (Task 13b)
        assert final_state(dump)["Spooler"]["status"] == "StopPending"
        assert rec["due"] > dump["clock"]  # the commit is still to land when the run ends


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


def test_scenario_suite_is_fast(wall_times):
    """Ordered last: the six live runs above took under 30 s together (settle runs on the ManualClock; only the
    0.5 s transport timeouts are real). Re-runs nothing."""
    if set(wall_times) != set(FAULTS):
        pytest.skip("needs all six test_scenario_under_fault runs in this session")
    assert sum(wall_times.values()) < 30, wall_times

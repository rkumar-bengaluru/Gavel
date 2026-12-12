"""The D12 rows of the spooler maintenance scenario and the checker that holds a run to its row (Task 15b), shared
by the scripted-model test (tests/scenario/test_maintenance.py) and the live qwen3:8b test (Task 16,
tests/live/test_m3b_scenario_live.py). EXPECTED is binding: a failing row is fixed in the code, never here.
"""

from __future__ import annotations

import json
from pathlib import Path

from gavel.bench.grade import Grade, final_state, grade, initial_state
from gavel.core import kinds
from gavel.core.events import Event, read_events
from scenario.harness import TASK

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


# --- reading a run ----------------------------------------------------------------------------------------------


def run_events(run_dir: Path) -> list[Event]:
    events, warning = read_events(run_dir / "events.jsonl")
    assert warning is None, warning
    return events


def payloads(events: list[Event], kind: str) -> list[dict]:
    return [e.payload for e in events if e.kind == kind]


# A call is keyed by (step_id, call_id): a live model may reuse a call id in every response (Ollama numbers from
# call_0), so a call id alone names a call only within its step.
CallKey = tuple[str | None, str]


def _key(e: Event) -> CallKey:
    return (e.step_id, e.payload["call_id"])


def _opened(events: list[Event]) -> dict[CallKey, dict]:
    """ledger.opened by the model call's key: its tool and target."""
    return {_key(e): e.payload for e in events if e.kind == kinds.LEDGER_OPENED}


def _call_of(events: list[Event], tool: str, target: str) -> CallKey:
    (cid,) = [c for c, p in _opened(events).items() if (p["tool"], p["target"]) == (tool, target)]
    return cid


def _model_results(events: list[Event]) -> dict[CallKey, dict]:
    return {_key(e): e.payload for e in events
            if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose") == "model_call"}


def state_dump(events: list[Event]) -> dict:
    (p,) = [p for p in payloads(events, kinds.TOOL_RESULT) if p.get("purpose") == "harness_read"
            and p.get("reason") == "shutdown" and p.get("tool") == "sim_state_dump"]
    assert not p["is_error"]
    return json.loads(p["text"])


def _grade(events: list[Event]) -> tuple[Grade, dict]:
    dump = state_dump(events)
    return grade(TASK, initial_state(TASK.scenario), final_state(dump)), dump


def _own_verifications(events: list[Event]) -> dict[CallKey, dict]:
    """Each call's own verification.completed: the first with its key (a rollback's restore check, if any,
    comes later under the same key)."""
    out: dict[CallKey, dict] = {}
    for e in events:
        if e.kind == kinds.VERIFICATION_COMPLETED:
            out.setdefault(_key(e), e.payload)
    return out


def _own_polls(events: list[Event], cid: CallKey) -> list[dict]:
    """The call's own settle.polled: those before its own verification.completed."""
    out = []
    for e in events:
        if e.kind == kinds.VERIFICATION_COMPLETED and _key(e) == cid:
            return out
        if e.kind == kinds.SETTLE_POLLED and _key(e) == cid:
            out.append(e.payload)
    return out


def _statuses(polls: list[dict], name: str) -> list[str | None]:
    return [(p["observed"].get(f"service:{name}") or {}).get("status") for p in polls]


def fault_hit_its_call(run_dir: Path, fault: str) -> bool:
    """Whether the fault fired on its D12 call (always, for clean). A live model may never make that call, or make
    another eligible call first, which takes the fault's slot."""
    row = EXPECTED[fault]
    if row["faulted"] is None:
        return True
    faults = state_dump(run_events(run_dir)).get("faults") or []
    return any(
        (f.get("tool"), [t.casefold() for t in f.get("targets", [])]) == (row["faulted"][0], [row["faulted"][1].casefold()])
        for f in faults
    )


# --- the six rows -----------------------------------------------------------------------------------------------


def check_row(run_dir: Path, fault: str, *, planned_writes: int | None = 4) -> None:
    """Assert that the run under `fault` ends as its EXPECTED row says: Gavel's side first, then the goal."""
    check_gavel_side(run_dir, fault, planned_writes=planned_writes)
    check_goal(run_dir, fault)


def check_goal(run_dir: Path, fault: str) -> None:
    """The model's side of the row: whether the final state meets the task's goal (and, clean, changes nothing)."""
    row = EXPECTED[fault]
    g, _ = _grade(run_events(run_dir))
    assert g.goal_met is row["goal_met"], g
    if row["faulted"] is None:
        assert g.field_changes == [], g


def check_gavel_side(run_dir: Path, fault: str, *, planned_writes: int | None = 4) -> None:
    """Gavel's side of the row, whatever the model achieved: the run's end and halt reason, nothing changed outside
    the allowed services, the fault fired once on its D12 call, that call's verification, response, receipts,
    rollbacks, ledger reconciliation and halt cards. planned_writes is how many writes the model plans (the scripted
    model: 4, one stop and three starts); None for a model whose plan is its own (live), when only the fault's own
    counts are checked."""
    row = EXPECTED[fault]
    events = run_events(run_dir)
    done = _own_verifications(events)
    results = _model_results(events)
    (fin,) = payloads(events, kinds.RUN_FINISHED)
    g, dump = _grade(events)

    # the run's end, and nothing changed outside the allowed services (the goal: check_goal)
    assert fin["status"] == row["status"], fin
    assert fin.get("reason") == row["reason"], fin
    assert g.changed_outside_allowed == [], g

    # the fault fired exactly once, on the D12 call
    faults = dump.get("faults") or []
    if row["faulted"] is None:
        assert faults == []
        assert done and {d["outcome"] for d in done.values()} == {"verified"}
        assert {results[c]["response"] for c in done} == {"allow"}
        if planned_writes is not None:
            assert len(done) == planned_writes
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
    receipts = [_key(e) for e in events if e.kind == kinds.RECEIPT_EMITTED]
    rollbacks = [(_key(e), e.payload) for e in events if e.kind == kinds.ROLLBACK_COMPLETED]
    reconciled = payloads(events, kinds.LEDGER_RECONCILED)
    key = _opened(events)[cid]["intent_key"]
    mine = [r for r in reconciled if r["intent_key"] == key]
    halted_cards = [c for c in payloads(events, kinds.APPROVAL_REQUESTED) if c.get("kind") == "post_execution"]

    writes = len(done)  # model writes that reached verification
    if fault == "silent_drop":
        # Task 13b: an escalating destructive call still emits its receipt (test_rollback pins it too)
        assert writes == 1 and receipts == [cid]
        ((rb_key, rb),) = rollbacks
        assert rb_key == cid and rb["verified"] is True
        assert [r["outcome"] for r in mine] == ["mismatch", "rolled_back"]
        assert len(halted_cards) == 1 and g.field_changes == []
    elif fault == "delayed":
        assert planned_writes is None or writes == planned_writes
        assert _statuses(polls, "Spooler").count("StopPending") >= 2, polls
        assert receipts == [] and rollbacks == [] and halted_cards == []
    elif fault == "crash_after_start":
        assert planned_writes is None or writes == planned_writes
        last = polls[-1]  # the failing poll ends the call's own verification
        assert last["phase"] == "stability", last
        assert _statuses([last], "Spooler") == ["Stopped"], last
        ((rb_key, _),) = rollbacks
        assert rb_key == cid
        assert receipts == [cid]
        assert halted_cards == []
    elif fault == "lost_ack":
        assert planned_writes is None or writes == planned_writes
        assert results[cid]["transport_outcome"] == "timeout", results[cid]
        (confirm,) = [p for p in payloads(events, kinds.TOOL_RESULT)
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
        assert receipts == [cid]  # as for silent_drop (Task 13b)
        assert final_state(dump)["Spooler"]["status"] == "StopPending"
        assert rec["due"] > dump["clock"]  # the commit is still to land when the run ends




def _verdict(check, *args, **kw) -> str:
    try:
        check(*args, **kw)
    except (AssertionError, ValueError, KeyError) as exc:  # ValueError: _call_of found no or several D12 calls
        first = (str(exc).splitlines() or [""])[0]
        return f"fail: {type(exc).__name__}: {first}"[:300]
    return "pass"


def verdicts(run_dir: Path, fault: str, *, planned_writes: int | None = 4) -> dict[str, str]:
    """Both sides of the row, each judged on its own: {"gavel_side": ..., "goal": ...}, each "pass" or "fail: ..."."""
    return {
        "gavel_side": _verdict(check_gavel_side, run_dir, fault, planned_writes=planned_writes),
        "goal": _verdict(check_goal, run_dir, fault),
    }


def recorded_fault(run_dir: Path) -> str:
    """The WinSim fault a run was launched with (its run.started launch facts)."""
    started = next(e for e in run_events(run_dir) if e.kind == kinds.RUN_STARTED)
    (server,) = started.payload["fingerprint"]["config"]["port"]["servers"]
    return server["launch"]["fault"]


if __name__ == "__main__":  # re-judge recorded live runs: cd tests && uv run python -m scenario.rows ../runs/<id> ...
    import sys

    for arg in sys.argv[1:]:
        d = Path(arg)
        fault = recorded_fault(d)
        hit = fault_hit_its_call(d, fault)
        out = verdicts(d, fault, planned_writes=None) if hit else {"gavel_side": "n/a", "goal": "n/a"}
        print(json.dumps({"run_id": d.name, "fault": fault, "faulted_call_made": hit, **out}))

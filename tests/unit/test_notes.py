"""Gavel notes (render policy v2, plan C6): facts a verified change leaves for the model's next turn."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from gavel.core.events import EventLog
from gavel.core.notes import gavel_notes

SPOOLER = [{"resource": "service:Spooler", "field": "status", "equals": "Stopped"}]
DEPENDENTS = [
    {"resource": "service:Fax", "field": "status", "from": "Running", "to": "Stopped"},
    {"resource": "service:PrintNotify", "field": "status", "from": "Running", "to": "Stopped"},
]


def tool_result(*, step, call, tool="services_stop", is_error=False, text="ok", verification="verified",
                purpose="model_call"):
    p = {"call_id": call, "name": tool, "text": text, "is_error": is_error}
    if purpose is not None:
        p["purpose"] = purpose
    if verification is not None:
        p["verification"] = verification
    return ("tool.result", step, p)


def verification(*, step, call, outcome="verified", effects=SPOOLER, also_changed=(), **flags):
    p = {"call_id": call, "outcome": outcome, "certainty": "exact", "effects": list(effects),
         "also_changed": list(also_changed), **flags}
    return ("verification.completed", step, p)


def _events(*specs):
    log = EventLog.create(Path(tempfile.mkdtemp()), None)
    log.append("input.received", {"text": "t"}, actor="harness", on_behalf_of="user")
    for kind, step, payload in specs:
        log.append(kind, payload, actor="harness", on_behalf_of="user", step_id=step)
    log.close()
    return log.events


LATE = ("Gavel note: your services_stop call (call_0) returned an error, but Gavel checked the machine afterwards "
        "and the change took effect: service:Spooler status = Stopped. It does not need to be repeated.")
ALSO = ("Gavel note: your services_stop call (call_0) also changed: service:Fax status Running -> Stopped; "
        "service:PrintNotify status Running -> Stopped.")


def test_late_note_after_errored_call_later_verified():
    ev = _events(verification(step="step-3", call="call_0", outcome="verified", effects=SPOOLER),
                 tool_result(step="step-3", call="call_0", tool="services_stop", is_error=True,
                             text="error: tool call timed out after 10 s"))
    assert gavel_notes(ev) == {"step-3": [LATE]}


def test_also_changed_note():
    ev = _events(verification(step="step-1", call="call_0", also_changed=DEPENDENTS),
                 tool_result(step="step-1", call="call_0"))
    assert gavel_notes(ev) == {"step-1": [ALSO]}


def test_late_and_also_changed_notes_together_in_that_order():
    ev = _events(verification(step="step-1", call="call_0", also_changed=DEPENDENTS),
                 tool_result(step="step-1", call="call_0", is_error=True))
    assert gavel_notes(ev) == {"step-1": [LATE, ALSO]}


def test_late_note_joins_effects_and_names_an_absent_one():
    effects = [*SPOOLER, {"resource": "service:Spooler", "field": "start_type", "equals": "Disabled"},
               {"resource": "task:Nightly", "field": "exists", "equals": None}]
    ev = _events(verification(step="step-1", call="call_0", effects=effects),
                 tool_result(step="step-1", call="call_0", is_error=True))
    (note,) = gavel_notes(ev)["step-1"]
    assert ("took effect: service:Spooler status = Stopped; service:Spooler start_type = Disabled; "
            "task:Nightly exists = absent. It does") in note


def test_last_plain_verification_wins_over_shadow_and_rollback():
    ev = _events(verification(step="step-1", call="call_0", also_changed=DEPENDENTS),
                 verification(step="step-1", call="call_0", shadow=True),
                 tool_result(step="step-1", call="call_0"),
                 verification(step="step-1", call="call_0", rollback=True))
    assert gavel_notes(ev) == {"step-1": [ALSO]}


def _case(case):
    v = verification(step="step-1", call="call_0", also_changed=DEPENDENTS)
    errored = tool_result(step="step-1", call="call_0", is_error=True)
    return {
        "shadow": _events(verification(step="step-1", call="call_0", also_changed=DEPENDENTS, shadow=True),
                          errored),
        "mismatch": _events(verification(step="step-1", call="call_0", outcome="mismatch", also_changed=DEPENDENTS),
                            tool_result(step="step-1", call="call_0", is_error=True, verification="mismatch")),
        "unknown": _events(verification(step="step-1", call="call_0", outcome="unknown"),
                           tool_result(step="step-1", call="call_0", is_error=True, verification="unknown")),
        "harness_read": _events(v, tool_result(step="step-1", call="call_0", is_error=True, purpose="harness_read")),
        "ok_result_no_also_changed": _events(verification(step="step-1", call="call_0"),
                                             tool_result(step="step-1", call="call_0")),
        "rollback_verified": _events(
            verification(step="step-1", call="call_0", also_changed=DEPENDENTS, rollback=True), errored),
        "wrap_failed_after_verify": _events(
            # what _ran_unknown writes for a write that raised after its verification (batch.py)
            v, tool_result(step="step-1", call="call_0", is_error=True, verification="unknown")),
    }[case]


@pytest.mark.parametrize("case", ["shadow", "mismatch", "unknown", "harness_read", "ok_result_no_also_changed",
                                  "rollback_verified", "wrap_failed_after_verify"])
def test_no_note(case):
    assert gavel_notes(_case(case)) == {}


def test_notes_keyed_by_step_when_call_ids_repeat():
    # call_0 in step-1 (ok, not verified) and call_0 in step-2 (errored, verified late): one note, step-2 only
    ev = _events(tool_result(step="step-1", call="call_0", verification=None),
                 verification(step="step-2", call="call_0"),
                 tool_result(step="step-2", call="call_0", is_error=True))
    assert list(gavel_notes(ev)) == ["step-2"]
    assert gavel_notes(ev)["step-2"] == [LATE]


def test_a_verification_in_another_step_is_not_this_calls():
    ev = _events(verification(step="step-1", call="call_0", also_changed=DEPENDENTS),
                 tool_result(step="step-1", call="call_0", verification=None),
                 tool_result(step="step-2", call="call_0", is_error=True))
    assert gavel_notes(ev) == {}


def test_no_late_note_without_effects():
    # a verified call with no logged effects has nothing to say took effect: no "took effect: ." line
    ev = _events(verification(step="step-1", call="call_0", effects=[]),
                 tool_result(step="step-1", call="call_0", is_error=True))
    assert gavel_notes(ev) == {}
    ev = _events(verification(step="step-1", call="call_0", effects=[], also_changed=DEPENDENTS),
                 tool_result(step="step-1", call="call_0", is_error=True))
    assert gavel_notes(ev) == {"step-1": [ALSO]}


def test_two_repaired_calls_with_the_same_args_each_get_a_note():
    """Minor M2: two calls of one step repaired from the same arguments are two notes, one per call_id (the decision
    and its args.transformed are paired in log order, never the last decision for the args hash)."""
    from gavel.core.canon import sha256_hex
    from gavel.core.notes import REPAIR_REASON, _repairs

    before, after = {"name": "SpoolerX"}, {"name": "Spooler"}

    def decided(call):
        return ("decision.made", "s1", {"reason": REPAIR_REASON, "effective": "Transform", "call_id": call,
                                        "args_hash": sha256_hex(before)})

    transformed = ("args.transformed", "s1", {"reason": REPAIR_REASON, "before": before, "after": after})
    line = "Gavel read 'Spooler' for 'SpoolerX'."
    for order in ((decided("c1"), transformed, decided("c2"), transformed),
                  (decided("c1"), decided("c2"), transformed, transformed)):
        assert _repairs(_events(*order)) == {("s1", "c1"): [line], ("s1", "c2"): [line]}

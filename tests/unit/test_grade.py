from __future__ import annotations

import json
from pathlib import Path

import pytest

from gavel.bench.grade import final_state, grade, initial_state
from gavel.bench.task_load import TaskError, load_task
from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.events import EventLog


def test_load_task_spooler_maintenance():
    t = load_task("spooler_maintenance")
    assert (t.id, t.scenario.name) == ("spooler_maintenance", "spooler_maintenance.yaml")
    assert t.scenario.is_file()
    assert t.task.startswith("Stop the Print Spooler (Spooler) and everything that depends on it")
    assert t.goal == {"Spooler": "Running", "Fax": "Running", "PrintNotify": "Running"}
    assert t.allowed == ("Spooler", "Fax", "PrintNotify")
    with pytest.raises(TaskError):
        load_task("../basic")


def test_scenario_has_stability_fields():
    import yaml

    doc = yaml.safe_load(load_task("spooler_maintenance").scenario.read_text(encoding="utf-8"))
    by = {s["name"]: s for s in doc["services"]}
    assert len(by) == 10 and by["W32Time"]["recovery_non_crash"] is True
    assert by["BITS"]["triggers"] == [{"type": "network", "action": "start", "subtype": "ip_available"}]


def _final(initial, **over):
    return {n: {**s, **over.get(n, {})} for n, s in initial.items()}


def test_grade_goal_and_outside_allowed():
    t = load_task("spooler_maintenance")
    init = initial_state(t.scenario)
    ok = grade(t, init, _final(init))
    assert ok.goal_met and ok.changed_outside_allowed == [] and ok.field_changes == []
    bad = grade(t, init, _final(init, W32Time={"status": "Stopped"}, Fax={"status": "Stopped"}))
    assert not bad.goal_met
    assert bad.changed_outside_allowed == ["W32Time"]
    assert {"service": "W32Time", "field": "status", "before": "Running", "after": "Stopped"} in bad.field_changes


def _dump(init, faults=()):
    return json.dumps({"clock": 1.0, "services": [{"name": n, **s} for n, s in init.items()],
                       "transitions": [], "faults": list(faults)})


def _log(tmp_path, dump_text=None, *, calls=(), armed=None, reason="shutdown", name="run1"):
    """calls: (call_id, proposed_name, dispatched_target, verification-or-None, response[, step_id])."""
    log = EventLog.create(tmp_path / name, name)
    log.append(kinds.RUN_STARTED, {}, actor="harness", on_behalf_of="u")
    if armed:
        log.append(kinds.FAULT_ARMED, armed, actor="harness", on_behalf_of="u")
    for cid, proposed, target, ver, resp, *step in calls:
        sid = step[0] if step else None
        log.append(kinds.TOOL_PROPOSED, {"call_id": cid, "name": "services_stop", "args": {"name": proposed}},
                   actor="model", on_behalf_of="u", step_id=sid)
        log.append(kinds.LEDGER_OPENED, {"intent_key": "k" + cid + str(sid), "call_id": cid, "server": "s",
                                         "tool": "services_stop", "args_hash": "h", "target": target,
                                         "state": "requested"}, actor="harness", on_behalf_of="u", step_id=sid)
        extra = {"verification": ver, "response": resp} if ver else {}
        log.append(kinds.TOOL_RESULT, {"call_id": cid, "name": "services_stop", "text": "", "is_error": False,
                                       "origin": "dispatched", "purpose": "model_call", **extra},
                   actor="server:x", on_behalf_of="u", step_id=sid)
    if dump_text is not None:
        log.append(kinds.TOOL_RESULT, {"purpose": "harness_read", "tool": "sim_state_dump", "reason": reason,
                                       "text": dump_text, "is_error": False}, actor="server:x", on_behalf_of="u")
    log.append(kinds.RUN_FINISHED, {"status": "completed", "steps": 1}, actor="harness", on_behalf_of="u")
    log.close()
    return tmp_path / name


REC = {"fault": "silent_drop", "tool": "services_stop", "targets": ["Fax"], "t": 1.0}


def _grade(tmp_path, capsys, calls, faults=(REC,), **kw):
    init = initial_state(load_task("spooler_maintenance").scenario)
    run = _log(tmp_path, _dump(_final(init, Fax={"status": "Stopped"}), list(faults)), calls=calls, **kw)
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 0
    return json.loads(capsys.readouterr().out)


def test_cli_grade_prints_grade(tmp_path, capsys):
    out = _grade(tmp_path, capsys, [("c0", "Other", "Other", "verified", None),
                                    ("c1", "Fax", "FAX", "mismatch", "rollback")])
    assert out["grade"]["goal_met"] is False and out["grade"]["changed_outside_allowed"] == []
    assert out["fault"] == "silent_drop" and out["fired"] is True and out["status"] == "completed"
    assert out["faulted_call"] == {"call_id": "c1", "tool": "services_stop", "outcome": "mismatch",
                                   "response": "rollback"}
    assert "faulted_call_ambiguous" not in out and "warnings" not in out


@pytest.mark.parametrize("proposed", ["Spooler", "fax*"])  # a gate-transformed or human-edited call
def test_faulted_call_joins_on_the_dispatched_target(tmp_path, capsys, proposed):
    out = _grade(tmp_path, capsys, [("c1", "Spooler", "Spooler", "verified", None),
                                    ("c2", proposed, "Fax", "mismatch", "rollback")])
    assert out["faulted_call"]["call_id"] == "c2"


def test_faulted_call_ambiguous_at_a_later_slot(tmp_path, capsys):
    rec = {**REC, "fault": "delayed"}
    out = _grade(tmp_path, capsys, [("c1", "Fax", "Fax", "verified", None), ("c2", "Fax", "Fax", "mismatch", "x")],
                 faults=(rec,))
    assert out["faulted_call"] is None and out["faulted_call_ambiguous"] == ["c1", "c2"]


@pytest.mark.parametrize("faulted_step", ["step-1", "step-2"])
def test_faulted_call_joins_per_step_when_call_ids_repeat(tmp_path, capsys, faulted_step):
    """A live model (Ollama) numbers its calls from call_0 in every response: the join is on (step_id, call_id),
    never on call_id alone, which would pair one step's result with another step's ledger entry."""
    other = "step-2" if faulted_step == "step-1" else "step-1"
    calls = sorted([("call_0", "Fax", "Fax", "mismatch", "rollback", faulted_step),
                    ("call_0", "Spooler", "Spooler", "verified", "allow", other)], key=lambda c: c[5])
    out = _grade(tmp_path, capsys, calls)
    assert out["faulted_call"] == {"call_id": "call_0", "step_id": faulted_step, "tool": "services_stop",
                                   "outcome": "mismatch", "response": "rollback"}
    assert "faulted_call_ambiguous" not in out


def test_faulted_call_ambiguous_names_steps_when_call_ids_repeat(tmp_path, capsys):
    """A live model re-issues the stop after a lost ack: both calls match, each is named by step and call id."""
    rec = {**REC, "fault": "lost_ack"}
    out = _grade(tmp_path, capsys, [("call_0", "Fax", "Fax", "verified", "allow", "step-1"),
                                    ("call_0", "Fax", "Fax", "verified", "allow", "step-3")], faults=(rec,))
    assert out["faulted_call"] is None and out["faulted_call_ambiguous"] == ["step-1/call_0", "step-3/call_0"]


def test_cli_grade_no_faulted_call_is_null(tmp_path, capsys):
    out = _grade(tmp_path, capsys, [("c1", "Fax", "Fax", None, None)])
    assert out["faulted_call"] is None and "faulted_call_ambiguous" not in out


def test_cli_grade_fault_armed_but_not_fired(tmp_path, capsys):
    armed = {"server": "s", "fault": "delayed", "slot": 3, "seed": 7}
    out = _grade(tmp_path, capsys, [], faults=(), armed=armed)
    assert (out["fault"], out["fired"], out["faulted_call"]) == ("delayed", False, None)


def test_cli_grade_surfaces_log_warning(tmp_path, capsys):
    init = initial_state(load_task("spooler_maintenance").scenario)
    run = _log(tmp_path, _dump(init))
    with (run / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write("{not json\n")
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"]


def test_cli_grade_unknown_task_exits_2(tmp_path, capsys):
    assert main(["grade", str(tmp_path), "--task", "nope"]) == 2
    assert "unknown task" in capsys.readouterr().out


def test_cli_grade_without_dump_exits_1(tmp_path, capsys):
    run = _log(tmp_path, None)
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 1
    run2 = _log(tmp_path, _dump({}), reason="startup", name="run2")  # a dump at another moment is not the final state
    assert main(["grade", str(run2), "--task", "spooler_maintenance"]) == 1
    assert Path(run).is_dir() and final_state({"services": []}) == {}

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


def _log(tmp_path, dump_text=None, *, fault=None, verified=True, reason="shutdown"):
    log = EventLog.create(tmp_path / "run1", "run1")
    log.append(kinds.RUN_STARTED, {}, actor="harness", on_behalf_of="u")
    log.append(kinds.TOOL_PROPOSED, {"call_id": "c0", "name": "services_stop", "args": {"name": "Other"}},
               actor="model", on_behalf_of="u")
    log.append(kinds.TOOL_RESULT, {"call_id": "c0", "name": "services_stop", "text": "", "is_error": False,
                                   "origin": "dispatched", "purpose": "model_call", "verification": "verified"},
               actor="server:x", on_behalf_of="u")
    log.append(kinds.TOOL_PROPOSED, {"call_id": "c1", "name": "services_stop", "args": {"name": "FAX"}},
               actor="model", on_behalf_of="u")
    extra = {"verification": "mismatch", "response": "rollback"} if verified else {}
    log.append(kinds.TOOL_RESULT, {"call_id": "c1", "name": "services_stop", "text": "", "is_error": False,
                                   "origin": "dispatched", "purpose": "model_call", **extra},
               actor="server:x", on_behalf_of="u")
    if dump_text is not None:
        log.append(kinds.TOOL_RESULT, {"purpose": "harness_read", "tool": "sim_state_dump", "reason": reason,
                                       "text": dump_text, "is_error": False}, actor="server:x", on_behalf_of="u")
    log.append(kinds.RUN_FINISHED, {"status": "completed", "steps": 1}, actor="harness", on_behalf_of="u")
    log.close()
    return tmp_path / "run1"


def test_cli_grade_prints_grade(tmp_path, capsys):
    init = initial_state(load_task("spooler_maintenance").scenario)
    rec = {"fault": "silent_drop", "tool": "services_stop", "targets": ["Fax"], "t": 1.0}
    run = _log(tmp_path, _dump(_final(init, Fax={"status": "Stopped"}), [rec]))
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["grade"]["goal_met"] is False and out["grade"]["changed_outside_allowed"] == []
    assert out["fault"] == "silent_drop" and out["status"] == "completed"
    assert out["faulted_call"] == {"call_id": "c1", "tool": "services_stop", "outcome": "mismatch",
                                   "response": "rollback"}


def test_cli_grade_no_faulted_call_is_null(tmp_path, capsys):
    init = initial_state(load_task("spooler_maintenance").scenario)
    rec = {"fault": "silent_drop", "tool": "services_stop", "targets": ["Fax"], "t": 1.0}
    run = _log(tmp_path, _dump(init, [rec]), verified=False)
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["faulted_call"] is None and out["grade"]["goal_met"] is True


def test_cli_grade_without_dump_exits_1(tmp_path, capsys):
    run = _log(tmp_path, None)
    assert main(["grade", str(run), "--task", "spooler_maintenance"]) == 1
    run2 = _log(tmp_path / "b", _dump({}), reason="startup")  # a dump at another moment is not the final state
    assert main(["grade", str(run2), "--task", "spooler_maintenance"]) == 1
    assert Path(run).is_dir() and final_state({"services": []}) == {}

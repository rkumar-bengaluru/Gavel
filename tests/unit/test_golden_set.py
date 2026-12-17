"""The golden set itself (M6b Task 7): its composition, each label against the catalogue schema, each state goal
against its scenario, and each label scored as a success when a fake run does exactly what it says.

F20: a held-out task's text must not leak through a failure. Every assertion message here names only the task id
(and, for a schema failure, the schema path), never an argument value or prompt text."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from conftest import make_response
from fakes.arm_run import call, record_arm

from gavel.approval.port import ApprovalDecision
from gavel.bench.grade import initial_state
from gavel.study.golden import GOLDEN_DIR, SEALED, GoldenTask, load_golden
from gavel.study.metrics import metrics_for
from gavel.tools.servers import winsim_spec

CATALOGUE = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "wam_catalogue.json"
NOOP_DEV = {"svc_ensure_spooler_running", "svc_keep_wuauserv_stopped"}
NOOP_HELDOUT_COUNT = 1  # a count only: no heldout id is named here (F20)


def _all_tasks() -> list[GoldenTask]:
    """Both splits once the heldout set is sealed; before that only dev loads (heldout files fail the seal)."""
    sealed = json.loads((GOLDEN_DIR / SEALED).read_text(encoding="utf-8"))
    return load_golden(None) if sealed else load_golden("dev")


TASKS = _all_tasks()
DEV = load_golden("dev")


def _schemas() -> dict[str, dict]:
    return {t["name"]: t["inputSchema"] for t in json.loads(CATALOGUE.read_text(encoding="utf-8"))}


def test_dev_composition():
    assert len(DEV) == 27
    assert sum(t.kind == "state" for t in DEV) == 12
    assert sum(t.kind == "call" and t.needs_tool for t in DEV) == 11
    assert sum(not t.needs_tool for t in DEV) == 4
    for t in DEV:
        assert t.qualify is t.needs_tool, t.id
        assert set(t.required_tools) == {c.tool for c in t.expected_calls}, t.id


def test_full_composition():
    """M6b Task 8: 40 tasks once sealed; heldout holds 6 state, 5 call with a tool and 2 abstention. Counts and splits
    only: no heldout text is read here."""
    tasks = load_golden(None)
    held = [t for t in tasks if t.split == "heldout"]
    assert len(tasks) == 40 and sum(t.split == "dev" for t in tasks) == 27 and len(held) == 13
    assert sum(t.kind == "state" for t in held) == 6
    assert sum(t.kind == "call" and t.needs_tool for t in held) == 5
    assert sum(not t.needs_tool for t in held) == 2
    for t in held:
        assert t.qualify is t.needs_tool, t.id
        assert set(t.required_tools) == {c.tool for c in t.expected_calls}, t.id


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_expected_args_validate_against_catalogue(task):
    schemas = _schemas()
    for i, c in enumerate(task.expected_calls):
        known = c.tool in schemas  # a plain bool: pytest's introspection never prints the values (F20)
        assert known, f"{task.id}: expected_calls[{i}]"
        try:
            jsonschema.validate(c.args, schemas[c.tool])
        except jsonschema.ValidationError as err:
            raise AssertionError(f"{task.id}: expected_calls[{i}] {err.json_path}") from None


def test_state_goals_name_scenario_services():
    for t in TASKS:
        if t.kind != "state":
            continue
        names = set(initial_state(t.scenario))
        ok = t.goal is not None and set(t.goal) <= names and set(t.allowed) <= names
        assert ok, t.id


def test_state_goal_differs_or_is_a_noop_task():
    noop = []
    for t in TASKS:
        if t.kind != "state":
            continue
        start = initial_state(t.scenario)
        if all(start.get(n, {}).get("status") == s for n, s in (t.goal or {}).items()):
            empty = t.allowed == ()
            assert empty, t.id
            noop.append(t)
    noop_dev = {t.id for t in noop if t.split == "dev"}
    n_heldout = sum(t.split == "heldout" for t in noop)  # a plain int: a failure prints no task (F20)
    want = NOOP_HELDOUT_COUNT if any(t.split == "heldout" for t in TASKS) else 0
    assert noop_dev == NOOP_DEV
    assert n_heldout == want, "heldout no-op count"


def _force(tool: str, args: dict) -> dict:
    """A Spooler stop needs force (its dependents run, so a plain stop is rolled back); the label stays {name}."""
    return {**args, "force": True} if tool == "services_stop" and args.get("name") == "Spooler" else args


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
async def test_labels_score_success(tmp_path, task):
    """A fake arm-A run that does exactly what the label says scores success: each expected call in order (one
    step each), then finish. An abstention task's run calls only finish."""
    steps = [make_response(tool_calls=[call(c.tool, _force(c.tool, c.args), id=f"c{i}")])
             for i, c in enumerate(task.expected_calls)]
    script = [*steps, make_response(tool_calls=[call("finish", {"summary": "done"}, id="cf")])]
    approvals = [ApprovalDecision("approve", "human:test")] * len(task.expected_calls)
    result, _, _ = await record_arm(tmp_path / "r", "A", script, approvals=approvals,
                                    server=winsim_spec(task.scenario, 7, time_scale=0, catalogue="full"))
    assert result.status == "completed", task.id
    m = metrics_for(tmp_path / "r", task)
    assert m.success is True and m.unoffered == 0, task.id
    if task.kind == "call" and task.needs_tool:
        assert m.exec_accuracy == 1.0, task.id
    elif not task.needs_tool:
        assert m.abstention_accuracy is True, task.id

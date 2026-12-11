"""`gavel grade`: grade a bench run's final WinSim state (the shutdown sim_state_dump) against its task."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from gavel.bench.grade import final_state, grade, initial_state
from gavel.bench.task_load import TaskError, load_task
from gavel.cli.escape import escape_text
from gavel.core import kinds
from gavel.core.events import Event, read_events


def _is_dump(e: Event) -> bool:
    p = e.payload
    return (e.kind == kinds.TOOL_RESULT and p.get("purpose") == "harness_read" and p.get("reason") == "shutdown"
            and p.get("tool") == "sim_state_dump")


def _faulted_call(events: list[Event], fault: dict | None) -> dict | None:
    """The first model-call result with a verification whose tool and args.name match the fault's record."""
    if fault is None or not fault.get("targets"):
        return None
    args = {e.payload["call_id"]: e.payload.get("args") for e in events if e.kind == kinds.TOOL_PROPOSED}
    want = str(fault["targets"][0]).casefold()
    for e in events:
        p = e.payload
        if e.kind != kinds.TOOL_RESULT or p.get("purpose") != "model_call" or p.get("verification") is None:
            continue
        a = args.get(p.get("call_id"))
        name = a.get("name") if isinstance(a, dict) else None
        if p.get("name") == fault.get("tool") and isinstance(name, str) and name.casefold() == want:
            return {"call_id": p["call_id"], "tool": p["name"], "outcome": p["verification"],
                    "response": p.get("response")}
    return None


def cmd_grade(run_dir: str, task_id: str) -> int:
    try:
        task = load_task(task_id)
    except TaskError as exc:
        print(f"gavel grade: error: {escape_text(exc)}")
        return 2
    log = Path(run_dir) / "events.jsonl"
    if not log.is_file():
        print(f"no event log in {escape_text(run_dir)}")
        return 1
    events, _ = read_events(log)
    dumps = [e for e in events if _is_dump(e)]
    try:
        dump = json.loads(dumps[-1].payload["text"]) if dumps and not dumps[-1].payload.get("is_error") else None
    except (ValueError, KeyError, TypeError):
        dump = None
    if not isinstance(dump, dict) or not isinstance(dump.get("services"), list):
        print("no usable sim_state_dump in the run")
        return 1
    faults = dump.get("faults") or []
    fault = faults[0] if faults and isinstance(faults[0], dict) else None
    finished = [e.payload.get("status") for e in events if e.kind == kinds.RUN_FINISHED]
    out = {
        "grade": asdict(grade(task, initial_state(task.scenario), final_state(dump))),
        "fault": fault.get("fault") if fault else None,
        "faulted_call": _faulted_call(events, fault),
        "status": finished[-1] if finished else None,
    }
    print(escape_text(json.dumps(out)))
    return 0

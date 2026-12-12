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


def _faulted_call(events: list[Event], fault: dict | None) -> tuple[dict | None, list[str]]:
    """(the faulted call, ambiguous candidates). A candidate is a model-call result with a verification whose
    ledger entry (the dispatched call: its tool and final args["name"]) matches the fault record. Exactly one
    is the faulted call; with more, which one took the slot is not in the log (a no-op does not consume it), so
    none is named and the candidates are listed instead (as step_id/call_id when the log has steps)."""
    if fault is None or not fault.get("targets"):
        return None, []
    # Keyed by (step_id, call_id): a model may reuse a call id in every response (Ollama numbers from call_0).
    opened = {(e.step_id, e.payload["call_id"]): e.payload for e in events if e.kind == kinds.LEDGER_OPENED}
    want = str(fault["targets"][0]).casefold()
    found = []
    for e in events:
        p = e.payload
        if e.kind != kinds.TOOL_RESULT or p.get("purpose") != "model_call" or p.get("verification") is None:
            continue
        o = opened.get((e.step_id, p.get("call_id")), {})
        target = o.get("target")
        if o.get("tool") == fault.get("tool") and isinstance(target, str) and target.casefold() == want:
            found.append({"call_id": p["call_id"], **({"step_id": e.step_id} if e.step_id is not None else {}),
                          "tool": o["tool"], "outcome": p["verification"], "response": p.get("response")})
    if len(found) == 1:
        return found[0], []
    return None, [f"{c['step_id']}/{c['call_id']}" if "step_id" in c else c["call_id"] for c in found]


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
    events, warning = read_events(log)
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
    armed = [e.payload for e in events if e.kind == kinds.FAULT_ARMED]
    name = fault.get("fault") if fault else (armed[0].get("fault") if armed else None)
    call, ambiguous = _faulted_call(events, fault)
    out = {
        "grade": asdict(grade(task, initial_state(task.scenario), final_state(dump))),
        "fault": name,
        "faulted_call": call,
        "status": finished[-1] if finished else None,
    }
    if name is not None:
        out["fired"] = fault is not None  # armed but never applied: false
    if ambiguous:
        out["faulted_call_ambiguous"] = ambiguous
    if warning:
        out["warnings"] = [warning]
    print(escape_text(json.dumps(out)))
    return 0

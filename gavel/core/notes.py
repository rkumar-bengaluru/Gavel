"""Gavel notes (render policy v2, design 8.1): facts a verified change leaves for the model's next turn.

A pure function of the event log. A note is written only for the model's own call (a `tool.result` with purpose
model_call) whose own verification is "verified", from the last `verification.completed` of the same
(step_id, call_id) that is neither a shadow observation nor a rollback's restore check. Calls are keyed by step
too, because Ollama reuses `call_0` in every response (plan C6).
"""

from __future__ import annotations

from collections.abc import Sequence

from gavel.core import kinds
from gavel.core.events import Event

LATE = ("Gavel note: your {tool} call ({call_id}) returned an error, but Gavel checked the machine afterwards and "
        "the change took effect: {effects}. It does not need to be repeated.")
ALSO_CHANGED = "Gavel note: your {tool} call ({call_id}) also changed: {items}."


def _equals(value: object) -> str:
    return "absent" if value is None else str(value)  # an absent-type effect, as the Finding's expected names it


def gavel_notes(events: Sequence[Event]) -> dict[str | None, list[str]]:
    """step_id -> note lines, in log order of the tool results."""
    verified: dict[tuple[str | None, str], dict] = {}
    for e in events:
        p = e.payload
        if e.kind == kinds.VERIFICATION_COMPLETED and not p.get("shadow") and not p.get("rollback"):
            verified[(e.step_id, p.get("call_id"))] = p  # the last one wins
    notes: dict[str | None, list[str]] = {}
    for e in events:
        p = e.payload
        if (e.kind != kinds.TOOL_RESULT or p.get("purpose", "model_call") != "model_call"
                or p.get("verification") != "verified"):
            continue
        v = verified.get((e.step_id, p.get("call_id")))
        if v is None or v.get("outcome") != "verified":
            continue
        lines = []
        if p.get("is_error") and v.get("effects"):  # no logged effect: nothing to say took effect
            effects = "; ".join(f"{x['resource']} {x['field']} = {_equals(x.get('equals'))}" for x in v["effects"])
            lines.append(LATE.format(tool=p["name"], call_id=p["call_id"], effects=effects))
        if changed := v.get("also_changed"):
            items = "; ".join(f"{x['resource']} {x['field']} {x['from']} -> {x['to']}" for x in changed)
            lines.append(ALSO_CHANGED.format(tool=p["name"], call_id=p["call_id"], items=items))
        if lines:
            notes.setdefault(e.step_id, []).extend(lines)
    return notes

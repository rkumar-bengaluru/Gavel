"""Gavel notes (render policy v2, design 8.1): facts a verified change leaves for the model's next turn, and (M6 D13,
F21) the target a read was repaired to from the live inventory, so the model does not carry its typo into a write.

A pure function of the event log. A note is written only for the model's own call (a `tool.result` with purpose
model_call) whose own verification is "verified", from the last `verification.completed` of the same
(step_id, call_id) that is neither a shadow observation nor a rollback's restore check. Calls are keyed by step
too, because Ollama reuses `call_0` in every response (plan C6).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.events import Event

LATE = ("Gavel note: your {tool} call ({call_id}) returned an error, but Gavel checked the machine afterwards and "
        "the change took effect: {effects}. It does not need to be repeated.")
ALSO_CHANGED = "Gavel note: your {tool} call ({call_id}) also changed: {items}."
REPAIRED = "Gavel read '{name}' for '{value}'."
REPAIR_REASON = "inventory_repair"


def _ascii(v: object) -> str:
    """As the floor's shown_ascii (core cannot import gavel.intercept): printable ASCII, anything else "?"."""
    return "".join(c if 0x20 <= ord(c) <= 0x7E else "?" for c in str(v))


def _repairs(events: Sequence[Event]) -> dict[tuple[str | None, str], list[str]]:
    """(step_id, call_id) -> REPAIRED lines: ArgValidate's inventory_repair decision names the call and the hash of
    the arguments it repaired; the args.transformed of that step whose `before` has that hash says to what. Decisions
    and transforms of one (step, hash) pair up in log order, so two calls repaired from the same arguments each get
    their own note (M2)."""
    decided: dict[tuple[str | None, str], deque[str]] = {}
    for e in events:
        p = e.payload
        if e.kind == kinds.DECISION_MADE and p.get("reason") == REPAIR_REASON and p.get("effective") == "Transform":
            decided.setdefault((e.step_id, p.get("args_hash")), deque()).append(p.get("call_id"))
    out: dict[tuple[str | None, str], list[str]] = {}
    for e in events:
        p = e.payload
        if e.kind != kinds.ARGS_TRANSFORMED or p.get("reason") != REPAIR_REASON or not isinstance(p.get("before"), dict):
            continue
        queue = decided.get((e.step_id, sha256_hex(p["before"])))
        call_id = queue.popleft() if queue else None
        after = p.get("after") if isinstance(p.get("after"), dict) else {}
        for k, v in after.items():
            if isinstance(call_id, str) and p["before"].get(k) != v:
                out.setdefault((e.step_id, call_id), []).append(REPAIRED.format(name=_ascii(v),
                                                                                value=_ascii(p["before"].get(k))))
    return out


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
    repairs = _repairs(events)
    for e in events:
        p = e.payload
        if e.kind == kinds.TOOL_RESULT and p.get("purpose", "model_call") == "model_call":
            notes.setdefault(e.step_id, []).extend(repairs.pop((e.step_id, p.get("call_id")), []))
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
    return {k: v for k, v in notes.items() if v}

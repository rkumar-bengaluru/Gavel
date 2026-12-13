"""Service rows, the state-derived preview and the restore settle spec of a service call, moved verbatim out
of executor.py (M4b-1 D1).

service_row reads one resource's fields through the probes; service_preview is the facts-and-values block of
the executor's preview (design 6.2). Nothing here appends an event or holds state.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from gavel.change.types import ProbeError, TemplateError

if TYPE_CHECKING:
    from gavel.change.probes import Probes
    from gavel.change.types import InverseAction, SnapshotRef
    from gavel.intercept.contract import ToolCall
    from gavel.tools.manifest import Settle
    from gavel.tools.registry import ToolRegistry

# What the scope row of a resource holds: each probe's fields, merged (svc_dependents under "dependents").
ROW_PROBES = ("svc_state", "svc_config", "svc_dependents")


def joined(names: list[str]) -> str:
    return ", ".join(names) if names else "none"


def shown(v: Any) -> str:
    """A receipt value: a string as it is, anything else as JSON."""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def scope_row(snap: SnapshotRef, name: Any) -> dict | None:
    if not isinstance(name, str):
        return None
    key = f"service:{name}".lower()
    return next((r for k, r in snap.scope.items() if k.lower() == key), None)


async def service_row(probes: Probes, plan: list[str], name: str) -> dict[str, Any]:
    """One resource's fields from the plan's row probes, in plan order; the reported names must agree."""
    row: dict[str, Any] = {}
    for probe in (p for p in plan if p in ROW_PROBES):
        value = await getattr(probes, probe)(name)
        if probe == "svc_dependents":
            row["dependents"] = value
            continue
        if "name" in row and value["name"] != row["name"]:
            raise ProbeError(probe, name, f"reported {value['name']!r}, not {row['name']!r}")
        row |= value
    if "name" not in row:
        raise TemplateError("the plan has no probe that reports the service name")
    if name.lower() != row["name"].lower():
        raise ProbeError(plan[0], name, f"reported another service: {row['name']!r}")
    return row


def service_preview(row: dict, args: dict) -> tuple[dict, dict[str, str]]:
    """The preview's facts and the values its template renders from, for one service row (design 6.2)."""
    dependents = [{"name": d["name"], "status": d["status"]} for d in row["dependents"]]
    force = args.get("force", False)
    if not isinstance(force, bool):
        raise TemplateError(f"force must be a boolean, got {force!r}")
    facts: dict[str, Any] = {k: row[k] for k in ("name", "display_name", "status", "start_mode") if k in row}
    facts |= {
        "dependents": dependents,
        "running_dependents": [d["name"] for d in dependents if d["status"] == "Running"],
        "force": force,
    }
    running = joined(facts["running_dependents"])
    values = {k: str(v) for k, v in facts.items() if isinstance(v, str | bool | int | float)}
    values |= {
        "dependents": joined([d["name"] for d in dependents]),
        "running_dependents": running,
        "force_note": f"-Force will also stop: {running}" if force else "Will fail if running dependents exist.",
    }
    return facts, values


def restore_settle(
    registry: ToolRegistry, call: ToolCall, actions: list[InverseAction], snap: SnapshotRef
) -> tuple[Settle, str]:
    """What the restore settles on: the inverse tool's settle spec (the first action's, else the first inverse
    step's), with every pending and terminal status of the original call's, and the longer deadline."""
    m = call.manifest
    tool = (actions or list(snap.inverse))[0].tool if (actions or snap.inverse) else call.name
    inv = registry.manifest((call.server, tool))
    base = inv.settle if inv is not None and inv.settle is not None else m.settle
    if base is None or m.settle is None:
        raise TemplateError(f"no settle spec to verify the restore of {call.name}")
    return base.model_copy(update={
        "pending": list(dict.fromkeys([*base.pending, *m.settle.pending])),
        "terminal": list(dict.fromkeys([*base.terminal, *m.settle.terminal])),
        "deadline_s": max(base.deadline_s, m.settle.deadline_s),
    }), tool

"""Resource rows, the state-derived preview and the restore settle spec of a call (design 6.2, 6.3; M4b-1 D1, D9).

service_row reads one service's fields through the probes (moved verbatim out of executor.py, D1); service_preview
is the facts-and-values block of the executor's preview. The scope template's prefix picks a call's kind (D9):
`service:<name>`, `task:<path><name>` or `process:<pid>@<start_time>`. task_row and process_row read the task and
process kinds; task XML is untrusted (D10): capped, no DOCTYPE or ENTITY, namespace-aware lookups (F10), and a
missing Actions or Principal is a ProbeError, never a hash over nothing. Nothing here appends an event or holds
state.
"""

from __future__ import annotations

import dataclasses
import json
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from gavel.change.templates import render_preview
from gavel.change.types import ProbeError, TemplateError
from gavel.core.canon import sha256_hex
from gavel.policies import list_name

if TYPE_CHECKING:
    from gavel.change.probes import Probes
    from gavel.change.types import InverseAction, Preview, SnapshotRef
    from gavel.intercept.contract import ToolCall
    from gavel.policies import PolicyLists
    from gavel.tools.manifest import Settle, ToolManifest
    from gavel.tools.registry import ToolRegistry

# What the scope row of a resource holds: each probe's fields, merged (svc_dependents under "dependents").
ROW_PROBES = ("svc_state", "svc_config", "svc_dependents")
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"  # Export-ScheduledTask's default namespace (F10)
XML_CAP = 256 * 1024  # D10: task XML larger than this (UTF-8 bytes) is refused before parsing
# What verify compares for a task or a process (expected effects and collateral, D9): the other fields describe a
# resource the change may have removed, so they would always differ.
VERIFIED_FIELDS = {"task": ("path", "name", "exists", "running_instances"), "process": ("pid", "start_time", "alive")}
# What must equal the approved preview at snapshot time (D8, F1): the same process, the same task definition.
IDENTITY_FIELDS = {"process": ("start_time", "name", "path"), "task": ("exists", "xml_core_hash")}
CRITICAL_LIST = "@lists/critical_processes"
TARGET_CHANGED = "the target changed after you approved it"
TASK_RUNNING = "task is running; deleting it does not stop the running instance"  # the design 5.5 text
NOT_ELEVATED = "the target is not elevated; Gavel will not run a change there"  # D25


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


# --- the task and process kinds (M4b-1 D9, D10) -----------------------------------------------------------------


def kind_of(m: ToolManifest) -> str:
    """service, task or process: the prefix of the manifest's first snapshot scope template (D9)."""
    scope = m.snapshot.scope if m.snapshot is not None else []
    head = scope[0].partition(":")[0] if scope else "service"
    return head if head in ("task", "process") else "service"


def _q(tag: str) -> str:
    return f"{{{TASK_NS}}}{tag}"


def _task_root(xml: Any) -> ET.Element:
    """The parsed task XML; ProbeError "unsafe xml" for anything over the cap or with a DOCTYPE or ENTITY (D10)."""
    if not isinstance(xml, str) or len(xml.encode("utf-8", "replace")) > XML_CAP or any(
            k in xml.upper() for k in ("<!DOCTYPE", "<!ENTITY")):
        raise ProbeError("task_export_xml", "xml", "unsafe xml")
    try:
        return ET.fromstring(xml)
    except (ET.ParseError, ValueError) as exc:
        raise ProbeError("task_export_xml", "xml", f"unparsable xml: {exc}") from exc


def task_xml_fields(xml: str) -> dict[str, str]:
    """The preview fields of a task's XML (D10): `actions`, each Exec as `Command Arguments` (another action type
    as its element name and ClassId) joined with `; `, and `principal`, the Actions' context principal (else the
    first) as `UserId` or `GroupId`, then ` (RunLevel)` when declared. ProbeError "no actions" / "no principal"."""
    root = _task_root(xml)
    actions = root.find(_q("Actions"))
    shown = []
    for a in actions if actions is not None else []:
        if a.tag == _q("Exec"):
            shown.append(f"{(a.findtext(_q('Command')) or '').strip()} {(a.findtext(_q('Arguments')) or '').strip()}")
        else:
            shown.append(f"{a.tag.rpartition('}')[2]} {(a.findtext(_q('ClassId')) or '').strip()}")
    shown = [t.strip() for t in shown if t.strip()]
    if actions is None or not shown:
        raise ProbeError("task_export_xml", "xml", "no actions")
    principals = list(root.iter(_q("Principal")))
    context = actions.get("Context")
    p = next((c for c in principals if context is not None and c.get("id") == context), None)
    p = p if p is not None else (principals[0] if principals else None)
    who = (p.findtext(_q("UserId")) or p.findtext(_q("GroupId")) or "").strip() if p is not None else ""
    if p is None or not who:
        raise ProbeError("task_export_xml", "xml", "no principal")
    level = (p.findtext(_q("RunLevel")) or "").strip()
    return {"actions": "; ".join(shown), "principal": f"{who} ({level})" if level else who}


def xml_core_hash(xml: str) -> str:
    """sha256_hex of the canonical XML (strip_text) of the Actions, Triggers and Settings elements (D9), after
    task_xml_fields has found the actions and the principal (F10: never a hash over nothing)."""
    task_xml_fields(xml)
    root = _task_root(xml)
    parts = []
    for tag in ("Actions", "Triggers", "Settings"):
        el = root.find(_q(tag))
        parts.append("" if el is None else ET.canonicalize(ET.tostring(el, encoding="unicode"), strip_text=True))
    return sha256_hex(parts)


async def task_row(probes: Any, path: str, name: str) -> dict[str, Any]:
    """{path, name, exists, state, last_run, next_run, running_instances, xml, xml_core_hash} (D9); a task that does
    not exist has None for every field but exists and running_instances."""
    raw = await probes.task(path, name)
    xml = raw["xml"]
    return {"path": path, "name": name, **{k: raw[k] for k in ("exists", "state", "last_run", "next_run")},
            "running_instances": raw["running_instances"], "xml": xml,
            "xml_core_hash": xml_core_hash(xml) if xml is not None else None}


async def process_row(probes: Any, pid: int, start_time: str | None) -> dict[str, Any]:
    """{pid, name, path, cmdline, start_time, owner, alive} from proc_snapshot and proc_alive (D9). With no
    start_time, exactly one process with that pid and a start time must exist (preview and snapshot); with one,
    the process need not exist any more (verify), and its other fields are then None."""
    procs = [p for p in await probes.process(f"pid:{pid}")
             if p["pid"] == pid and (start_time is None or p["start_time"] == start_time)]
    if start_time is None:
        if len(procs) != 1 or not isinstance(procs[0]["start_time"], str):
            raise ProbeError("proc_snapshot", f"pid:{pid}", "no single process with a start time")
        start_time = procs[0]["start_time"]
    alive = await probes.probe("proc_alive", {"pid": str(pid), "start_time": start_time})
    if not isinstance(alive, bool):
        raise ProbeError("proc_alive", f"{pid}@{start_time}", f"not a boolean: {alive!r}")
    p = procs[0] if procs else {}
    return {"pid": pid, **{k: p.get(k) for k in ("name", "path", "cmdline")}, "start_time": start_time,
            "owner": p.get("owner"), "alive": alive}


def _task_args(args: dict) -> tuple[str, str]:
    path, name = args.get("taskPath"), args.get("taskName")
    if not isinstance(path, str) or not isinstance(name, str):
        raise TemplateError("the call has no taskPath and taskName")
    return path, name


async def read_target(call: ToolCall, probes: Any, plan: list[str],
                      service: Callable[..., Awaitable[dict]]) -> tuple[str, dict]:
    """(scope key, row) of the call's target for preview and snapshot, which must exist (fail closed). A service
    is read through `service` (the executor's _row, where tests arm faults); a process call must carry a pid
    (Task 8's TargetResolve turns a name into one)."""
    kind = kind_of(call.manifest)
    if kind == "task":
        path, name = _task_args(call.args)
        row = await task_row(probes, path, name)
        if row["exists"] is not True:
            raise ProbeError("task_exists", f"{path}{name}", "no such task")
        return f"task:{path}{name}", row
    if kind == "process":
        pid = call.args.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool):
            raise TemplateError("the call has no pid")
        row = await process_row(probes, pid, None)
        if row["alive"] is not True:
            raise ProbeError("proc_alive", f"{pid}@{row['start_time']}", "the process is not alive")
        return f"process:{pid}@{row['start_time']}", row
    name = call.args.get("name")
    if not isinstance(name, str):
        raise TemplateError("the call has no service name")
    row = await service(probes, plan, name)
    return f"service:{row['name']}", row


async def read_resource(probes: Any, res: str) -> dict:
    """One task or process scope resource's row now (it may no longer exist)."""
    kind, _, rest = res.partition(":")
    if kind == "task" and "\\" in rest:
        path, _, name = rest.rpartition("\\")
        return await task_row(probes, path + "\\", name)
    pid, _, start = rest.partition("@")
    if kind == "process" and pid.isascii() and pid.isdigit() and start:
        return await process_row(probes, int(pid), start)
    raise TemplateError(f"resource {res!r} is outside the grammar")


def _text(v: Any, none: str = "unknown") -> str:
    return none if v is None else str(v)


def resource_preview(kind: str, row: dict) -> tuple[dict, dict[str, str]]:
    """The preview's facts and template values for a task or process row (D10, D11)."""
    if kind == "task":
        fields = task_xml_fields(row["xml"])
        facts = {k: row[k] for k in ("path", "name", "exists", "state", "last_run", "next_run", "running_instances",
                                     "xml_core_hash")} | fields
        values = {"taskPath": row["path"], "taskName": row["name"], "state": _text(row["state"]),
                  "next_run": _text(row["next_run"], "none"), **fields}
        return facts, values
    facts = {k: row[k] for k in ("pid", "name", "path", "cmdline", "start_time", "owner", "alive")}
    return facts, {k: _text(v) for k, v in facts.items()}


def resource_target(call: ToolCall, snap: SnapshotRef | None, pv: Preview | None = None) -> str | None:
    """The ledger target (F7): the task or process scope key; None for a service (the ledger keeps `name`). With
    no snapshot, a pid-only process call falls back to the approved preview's `process:<pid>@<start_time>`."""
    kind = kind_of(call.manifest)
    if kind == "task":
        path, name = call.args.get("taskPath"), call.args.get("taskName")
        return f"task:{path}{name}" if isinstance(path, str) and isinstance(name, str) else None
    if kind == "process":
        key = next((k for k in (snap.scope if snap is not None else {}) if k.startswith("process:")), None)
        pid, facts = call.args.get("pid"), pv.facts if pv is not None else {}
        if key is None and isinstance(pid, int) and facts.get("pid") == pid and isinstance(facts.get("start_time"), str):
            key = f"process:{pid}@{facts['start_time']}"
        return key
    return None


def target_facts(call: ToolCall, snap: SnapshotRef | None, pv: Preview | None) -> dict:
    """What a task or process call's effect templates expand from: the snapshot's target row, else the approved
    preview's facts, else nothing (a process effect then cannot expand: TemplateError, fail closed)."""
    key = resource_target(call, snap)
    if snap is not None:
        if key is None or key not in snap.scope:
            raise TemplateError(f"the snapshot scope does not include the target {key}")
        return dict(snap.scope[key])
    return dict(pv.facts) if pv is not None else {}


def verified_row(res: str, row: dict) -> dict:
    """The fields verify compares (VERIFIED_FIELDS); a service row is unchanged."""
    fields = VERIFIED_FIELDS.get(res.partition(":")[0])
    return row if fields is None else {k: row.get(k) for k in fields}


def verified_snap(snap: SnapshotRef | None) -> SnapshotRef | None:
    if snap is None:
        return None
    return dataclasses.replace(snap, scope={res: verified_row(res, row) for res, row in snap.scope.items()})


# --- TargetResolve, the snapshot identity check and the dispatch precheck (M4b-1 D7, D8, D25) -------------------


def is_critical_name(name: Any, lists: PolicyLists, ref: str | None = CRITICAL_LIST) -> bool:
    """Whether a resolved process name is on the deny list (`ref`, default critical_processes), casefolded with
    `.exe` removed: the one test TargetResolve and the precheck both apply (P17). A non-string name is critical
    (fail closed)."""
    if not isinstance(name, str):
        return True
    return name.strip().casefold().removesuffix(".exe") in lists.folded(list_name(ref) or "")


def same_resource(call: ToolCall, open_target: Any) -> bool:
    """Whether an open ledger entry's target is this call's resource (P2, design 9.5): a service by `name`
    (case-insensitive), a task by `task:<taskPath><taskName>`, a process by any `process:<pid>@...` of its pid."""
    if not isinstance(open_target, str):
        return False
    kind, args = kind_of(call.manifest), call.args
    if kind == "process":
        pid = args.get("pid")
        return isinstance(pid, int) and not isinstance(pid, bool) and open_target.startswith(f"process:{pid}@")
    want = resource_target(call, None) if kind == "task" else args.get("name")
    return isinstance(want, str) and want.casefold() == open_target.casefold()


def identity_change(kind: str, preview_row: dict | None, snap_row: dict) -> str | None:
    """The first identity field (IDENTITY_FIELDS) where the snapshot's target row differs from the approved
    preview's facts, "preview" when there is no approved preview, else None (a service has no identity check)."""
    if kind not in IDENTITY_FIELDS:
        return None
    if preview_row is None:
        return "preview"
    return next((f for f in IDENTITY_FIELDS[kind] if preview_row.get(f) != snap_row.get(f)), None)


async def run_precheck(call: ToolCall, snap: SnapshotRef | None, probes: Any, *, elevated: bool | None,
                       lists: PolicyLists) -> tuple[str, str] | None:
    """The dispatch precheck (D8): (reason, model message) when the call must not be sent, else None.
    - not_elevated: a non-read call to a target whose recorded elevation is not True (D25);
    - unresolved_name: a name_to_pids tool that still carries `name` (F6: TargetResolve was shadowed or absent);
    - critical_process: the snapshot row's name is on the manifest's deny_resolved_names list (F6);
    - the manifest's dispatch_precheck probes against the snapshot: task_running_instances with its `require`
      (task_running) and proc_alive on the snapshot's pid@start_time (target_changed, the PID-reuse guard).
    A task or process call with no snapshot target row to compare is target_changed (fail closed)."""
    m = call.manifest
    if m.risk != "read" and elevated is not True:
        return "not_elevated", NOT_ELEVATED
    if m.transform is not None and m.transform.name_to_pids and "name" in call.args:
        return "unresolved_name", f"'{call.name}' needs one pid; Gavel will not send it by name."
    deny_ref = m.args_rules.deny_resolved_names if m.args_rules is not None else None
    kind = kind_of(m)
    if kind == "service" and (m.dispatch_precheck is not None or deny_ref is not None):
        raise TemplateError(f"{call.name}: a dispatch precheck on a service target is not supported")  # fail closed
    if kind == "service" or (m.dispatch_precheck is None and deny_ref is None):
        return None
    key = resource_target(call, snap)
    row = snap.scope.get(key) if snap is not None and key is not None else None
    if row is None:
        return "target_changed", TARGET_CHANGED
    if deny_ref is not None and is_critical_name(row.get("name"), lists, deny_ref):
        # lazily: the floor imports the registry, which imports this module
        from gavel.intercept.floor import shown_ascii

        name = shown_ascii(str(row.get("name")))  # a machine-supplied name (F32)
        return "critical_process", f"'{name}' is a critical system process; Gavel will not run '{call.name}' on it."
    check = m.dispatch_precheck
    if check is not None and set(check.require) - {"running_instances"}:
        raise TemplateError(f"unsupported dispatch_precheck require: {sorted(check.require)}")
    for probe in check.probes if check is not None else []:
        if probe == "task_running_instances":
            running = await probes.probe(probe, {"path": row["path"], "task": row["name"]})
            if not isinstance(running, list):
                raise ProbeError(probe, key, f"unexpected shape: {running!r}")
            want = check.require.get("running_instances")
            if want is not None and len(running) != want:
                return "task_running", TASK_RUNNING
        elif probe == "proc_alive":
            if await probes.probe(probe, {"pid": str(row["pid"]), "start_time": row["start_time"]}) is not True:
                return "target_changed", f"process {row['pid']} is no longer the process that was approved"
        else:
            raise TemplateError(f"unsupported dispatch_precheck probe: {probe}")
    return None


def compensate_text(call: ToolCall, snap: SnapshotRef | None) -> str | None:
    """The manifest's compensate.offer_to_human filled from the snapshot's target row (D14, D17 fields; a missing
    value reads "unknown"); None when nothing is declared or there is no row to fill it from."""
    m = call.manifest
    key = resource_target(call, snap)
    if m.compensate is None or snap is None or key not in snap.scope:
        return None
    values = {k: _text(v) for k, v in snap.scope[key].items() if not isinstance(v, dict | list)}
    try:
        return render_preview(m.compensate.offer_to_human, values)
    except TemplateError:  # an offer that cannot be filled is not shown (it is never executed either way)
        return None

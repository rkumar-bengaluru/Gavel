"""The manifest template grammar (design 5.4, plan D17): a fixed set of forms, never an evaluator.

Anything outside these forms, or a value they need that is missing, raises TemplateError, so a manifest
cannot make the harness look up attributes or run code, and a bad template fails closed.

- resources: `service:{name}`, `service:{d} for d in <dependents|running_dependents|depends_on>`,
  `task:{taskPath}{taskName}` (from the args) and `process:{pid}@{start_time}` (from the target's facts; M4b-1 D9);
- effects: a resource template plus `when: force` / `when: not force`;
- inverse args: `{name}`, and `{d.name}` under `for_each: d in snapshot.<dependents|depends_on>( if d.status == <Status>)?`;
- harness-action inverse args (M4b-1 D12): `{taskPath}`, `{taskName}` and `@snapshot.task_export_xml` (the target
  task row's exported XML), for a known action only (gavel/change/actions.py::HARNESS_ACTIONS);
- preview text: `string.Formatter` with plain `{key}` fields only.
"""

from __future__ import annotations

import re
import string
from typing import TYPE_CHECKING, Any

from gavel.change.actions import HARNESS_ACTIONS
from gavel.change.types import InverseAction, TemplateError
from gavel.verify.normalise import STATUS_NAMES

if TYPE_CHECKING:
    from gavel.tools.manifest import Effect, InverseStep

_TARGET = "service:{name}"
_TASK = "task:{taskPath}{taskName}"
_PROCESS = "process:{pid}@{start_time}"
_FOR_EACH_RESOURCE = re.compile(r"service:\{d\} for d in (dependents|running_dependents|depends_on)", re.ASCII)
_FOR_EACH_INVERSE = re.compile(
    r"d in snapshot\.(dependents|depends_on)(?: if d\.status == (" + "|".join(STATUS_NAMES) + r"))?", re.ASCII
)
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)


def _fill(template: str, values: dict[str, str], allowed: set[str] | None = None) -> str:
    """Substitute plain {field}s. A field must be an identifier (or one of `allowed`), with no conversion and no
    format spec, and present in values."""
    if not isinstance(template, str):
        raise TemplateError(f"template is not a string: {template!r}")
    out = []
    try:
        parts = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise TemplateError(f"bad template {template!r}: {exc}") from exc
    for literal, field, spec, conversion in parts:
        out.append(literal)
        if field is None:
            continue
        ok = field in allowed if allowed is not None else _KEY.fullmatch(field) is not None
        if not ok or spec or conversion:
            raise TemplateError(f"template {template!r}: field {{{field}}} is outside the grammar")
        if field not in values:
            raise TemplateError(f"template {template!r}: no value for {{{field}}}")
        out.append(str(values[field]))
    return "".join(out)


def render_preview(template: str, values: dict[str, str]) -> str:
    return _fill(template, values)


def _target_name(args: dict, facts: dict) -> str:
    name = facts.get("name", args.get("name"))
    if not isinstance(name, str) or not name:
        raise TemplateError("no target name")
    return name


def _names(facts: dict, key: str) -> list[str]:
    if key not in facts or not isinstance(facts[key], list):
        raise TemplateError(f"no {key} to expand")
    out = []
    for d in facts[key]:
        n = d.get("name") if isinstance(d, dict) else d
        if not isinstance(n, str) or not n:
            raise TemplateError(f"{key}: an entry has no name")
        out.append(n)
    return out


def _text_arg(args: dict, key: str) -> str:
    v = args.get(key)
    if not isinstance(v, str) or not v:
        raise TemplateError(f"no {key}")
    return v


def _process_key(args: dict, facts: dict) -> str:
    """<pid>@<start_time>: the pid from the facts (else the args), the start time from the facts only."""
    pid, start = facts.get("pid", args.get("pid")), facts.get("start_time")
    if not isinstance(pid, int) or isinstance(pid, bool) or not isinstance(start, str) or not start:
        raise TemplateError("no pid and start_time")
    return f"{pid}@{start}"


def expand_resources(templates: list[str], args: dict, facts: dict) -> list[str]:
    """The resources the templates name, in order, each once."""
    out: list[str] = []
    for t in templates:
        if t == _TARGET:
            found = [f"service:{_target_name(args, facts)}"]
        elif isinstance(t, str) and (m := _FOR_EACH_RESOURCE.fullmatch(t)):
            found = [f"service:{n}" for n in _names(facts, m.group(1))]
        elif t == _TASK:
            found = [f"task:{_text_arg(args, 'taskPath')}{_text_arg(args, 'taskName')}"]
        elif t == _PROCESS:
            found = [f"process:{_process_key(args, facts)}"]
        else:
            raise TemplateError(f"resource template {t!r} is outside the grammar")
        out += [r for r in found if r not in out]
    return out


def _force(args: dict) -> bool:
    force = args.get("force", False)
    if not isinstance(force, bool):
        raise TemplateError(f"force must be a boolean, got {force!r}")
    return force


def expand_effects(effects: list[Effect], args: dict, facts: dict) -> list[tuple[str, Effect]]:
    """(resource, effect) for every effect whose `when` holds, its resource template expanded."""
    force = _force(args)
    out: list[tuple[str, Effect]] = []
    for e in effects:
        if (e.when == "force" and not force) or (e.when == "not force" and force):
            continue
        out += [(r, e) for r in expand_resources([e.resource], args, facts)]
    return out


def _items(scope: dict, target: str, key: str) -> list[dict[str, Any]]:
    """snapshot.<key> of the target: [{name, status}] (a depends_on entry's status from its own scope row)."""
    fields = scope.get(f"service:{target}")
    if not isinstance(fields, dict):
        raise TemplateError(f"service:{target} is not in the snapshot scope")
    items = []
    for n in _names(fields, key):
        if key == "dependents":
            status = next(d.get("status") for d in fields[key] if d.get("name") == n)
        else:
            row = scope.get(f"service:{n}")
            status = row.get("status") if isinstance(row, dict) else None
        items.append({"name": n, "status": status})
    return items


_SNAPSHOT_XML = "@snapshot.task_export_xml"


def _harness_inverse(step: InverseStep, args: dict, scope: dict) -> InverseAction:
    """A harness-action inverse (M4b-1 D12): `{taskPath}`/`{taskName}` from the call, `@snapshot.task_export_xml`
    from the snapshot's task row. An unknown action, or a value that cannot be filled, is a TemplateError."""
    action = step.harness_action
    if action not in HARNESS_ACTIONS or step.for_each is not None:
        raise TemplateError(f"harness action {action!r} is outside the grammar")
    values = {"taskPath": _text_arg(args, "taskPath"), "taskName": _text_arg(args, "taskName")}
    row = scope.get(f"task:{values['taskPath']}{values['taskName']}")
    out = {}
    for k, v in step.args.items():
        if v == _SNAPSHOT_XML:
            xml = row.get("xml") if isinstance(row, dict) else None
            if not isinstance(xml, str) or not xml:
                raise TemplateError("the snapshot has no exported task XML to restore from")
            out[k] = xml
        else:
            out[k] = _fill(v, values, set(values))
    return InverseAction(action, out, harness_action=action)


def derive_inverse(inverse: list[InverseStep], args: dict, scope: dict) -> tuple[InverseAction, ...]:
    """The inverse actions, derived before execution from the snapshot scope (design 6.3). Harness actions are never
    mixed with tool steps (fail closed)."""
    harness = [step.harness_action is not None for step in inverse]
    if any(harness):
        if not all(harness):
            raise TemplateError("an inverse mixes harness actions and tool steps")
        return tuple(_harness_inverse(step, args, scope) for step in inverse)
    name = _target_name(args, {})
    out: list[InverseAction] = []
    for step in inverse:
        if step.for_each is None:
            out.append(InverseAction(step.tool, {k: _fill(v, {"name": name}, {"name"}) for k, v in step.args.items()}))
            continue
        m = _FOR_EACH_INVERSE.fullmatch(step.for_each)
        if m is None:
            raise TemplateError(f"for_each {step.for_each!r} is outside the grammar")
        for d in _items(scope, name, m.group(1)):
            if m.group(2) is not None:
                if d["status"] is None:
                    raise TemplateError(f"no status for {d['name']} in the snapshot scope")
                if d["status"] != m.group(2):
                    continue
            values = {"name": name, "d.name": d["name"]}
            out.append(InverseAction(step.tool, {k: _fill(v, values, {"name", "d.name"}) for k, v in step.args.items()}))
    return tuple(out)

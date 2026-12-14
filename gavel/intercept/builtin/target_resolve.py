"""TargetResolve: a process name becomes one pid, and resolved targets are checked (design 4.6, 5.6; plan D7).

ArgValidate has no probe access; the executor owns the probes (design 4.11), so this is its own transform at
priority 35. It acts for a manifest with `transform.name_to_pids`, `args_rules.deny_resolved_names` or
`args_rules.max_targets`, and reads `executor.resolve_processes` (one proc_snapshot harness read). In order (P14):
nothing matches is `no_target`; more than one match is `name_matches_many`, listing each `pid name` (owner
question 1: one process per call in M4b-1); more than `max_targets` is `max_targets`; a resolved name on the deny
list is `critical_process`. A name that resolves to one process becomes the semantic Transform
[remove /name, add /pid], so the call escalates (4.4) and the chain runs again on {pid}, where the resolved-name
check applies once more. A probe failure raises: host_error (fail closed). Every machine-supplied name in a message
passes through the floor's shown_ascii (F32).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gavel.change.rows import is_critical_name
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Deny,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    Transform,
    Verdict,
)
from gavel.intercept.floor import shown_ascii

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor
    from gavel.tools.manifest import ToolManifest
    from gavel.tools.registry import ToolRegistry

SHOWN_MATCHES = 20  # name_matches_many lists at most this many `pid name` lines, then "and N more" (P14)


def _acts_on(m: ToolManifest) -> bool:
    rules = m.args_rules
    return (m.transform is not None and m.transform.name_to_pids) or (
        rules is not None and (rules.deny_resolved_names is not None or rules.max_targets is not None))


def _pid(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _many(name: str, procs: list[dict], tool: str) -> str:
    lines = [f"{p['pid']} {shown_ascii(str(p.get('name')))}" for p in procs[:SHOWN_MATCHES]]
    if len(procs) > SHOWN_MATCHES:
        lines.append(f"and {len(procs) - SHOWN_MATCHES} more")
    return (f"'{shown_ascii(name)}' matches {len(procs)} processes; Gavel will not act on a name that matches more "
            f"than one. Call {tool} with one pid per process:\n" + "\n".join(lines))


class TargetResolve:
    id = "target_resolve"
    version = "1"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 35
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, executor: ChangeExecutor, registry: ToolRegistry, *, mode: Mode = "enforce") -> None:
        self.executor = executor
        self.registry = registry
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        call = ctx.tool
        assert call is not None
        m = call.manifest
        if not _acts_on(m):
            return None
        name, pid = call.args.get("name"), call.args.get("pid")
        by_name = m.transform is not None and m.transform.name_to_pids and "name" in call.args and "pid" not in call.args
        if by_name and isinstance(name, str):
            target = f"name:{name}"
        elif _pid(pid):
            target = f"pid:{pid}"
        else:
            return None  # nothing to resolve: one_of and the types are PolicyGate's, the precheck's backstop
        procs = await self.executor.resolve_processes(target, step_id=ctx.step_id)  # type: ignore[attr-defined]
        shown = shown_ascii(name if by_name else str(pid))
        if not procs:
            return Deny("no_target", f"No running process matches {'name' if by_name else 'pid'} '{shown}'.")
        if len(procs) > 1 and by_name:
            return Deny("name_matches_many", _many(str(name), procs, call.name))
        rules = m.args_rules
        if rules is not None and rules.max_targets is not None and len(procs) > rules.max_targets:
            return Deny("max_targets", f"'{shown}' matches {len(procs)} processes; '{call.name}' may act on at most "
                                       f"{rules.max_targets}.")
        ref = rules.deny_resolved_names if rules is not None else None
        for p in procs:
            if ref is not None and is_critical_name(p.get("name"), self.registry.lists, ref):
                return Deny("critical_process", f"Process {p.get('pid')} '{shown_ascii(str(p.get('name')))}' is a "
                                                f"critical system process; Gavel will not run '{call.name}' on it.")
        if by_name:
            patch = [{"op": "remove", "path": "/name"}, {"op": "add", "path": "/pid", "value": procs[0]["pid"]}]
            return Transform(patch=patch, reason="name_to_pids", semantic=True)
        return None

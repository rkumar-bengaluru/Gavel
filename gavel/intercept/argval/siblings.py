"""Checks that look beyond one call's own schema: a sibling tool that fits (F7) and a write after a failed read."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.intercept.argval.schema import first_error, properties, undeclared

if TYPE_CHECKING:
    from gavel.core.events import Event
    from gavel.tools.manifest import ToolManifest
    from gavel.tools.registry import ToolRegistry

_RANK = {"read": 0, "write": 1, "destructive": 2}


def wrong_tool(args: dict, tool: str, risk: str, schemas: Mapping[str, tuple[str, dict]]) -> str | None:
    """The one other tool of the category whose schema the call fits, when the call failed its own schema or carries
    a key it does not declare; None otherwise (F7). `schemas` maps each visible tool of the category to (risk, input
    schema). A sibling of higher risk is never named, so a read is never steered toward a write; a sibling must
    declare every key given and validate the call; an empty call names no sibling."""
    own = schemas.get(tool)
    if own is None or not args or not (undeclared(own[1], args) or first_error(own[1], args) is not None):
        return None
    ceiling = _RANK.get(risk, 0)
    fits = [
        name for name, (r, schema) in sorted(schemas.items())
        if name != tool and _RANK.get(r, 99) <= ceiling and properties(schema) is not None
        and not undeclared(schema, args) and first_error(schema, args) is None
    ]
    return fits[0] if len(fits) == 1 else None


def inventory_arg(manifest: ToolManifest) -> str | None:
    """The argument whose policy declares `inventory` (D13; the field itself ships in Task 14, so a manifest
    without it, every shipped one today, has none)."""
    return next((a for a, p in sorted(manifest.args_policy.items()) if getattr(p, "inventory", None)), None)


def _target(manifest: ToolManifest, args: Any) -> str | None:
    arg = inventory_arg(manifest)
    value = args.get(arg) if arg is not None and isinstance(args, dict) else None
    return value.casefold() if isinstance(value, str) else None


def failed_read_target(history: Sequence[Event], registry: ToolRegistry, category: str, target: str) -> str | None:
    """The name of the same-category read whose latest model-call result for `target` (casefolded) was an error,
    else None: a later read of the target that succeeded clears it. A result joins its tool.proposed by (step_id,
    call_id), never call_id alone (Ollama reuses call_0); calls of one step that share an id are matched in order,
    as a batch's results come back in call order."""
    want = target.casefold()
    proposed: dict[tuple[str | None, str], list[tuple[str, Any]]] = {}
    served: dict[tuple[str | None, str], int] = {}
    failed: str | None = None
    for e in history:
        p = e.payload
        key = (e.step_id, p.get("call_id"))
        if e.kind == kinds.TOOL_PROPOSED and isinstance(p.get("call_id"), str):
            proposed.setdefault(key, []).append((p.get("name"), p.get("args")))
        elif e.kind == kinds.TOOL_RESULT and p.get("purpose", "model_call") == "model_call":
            n = served[key] = served.get(key, -1) + 1
            rows = proposed.get(key, [])
            name, args = rows[n] if n < len(rows) else (None, None)
            resolved = registry.resolve(name) if isinstance(name, str) else None
            if resolved is None or resolved[1].risk != "read" or resolved[1].category != category:
                continue
            if _target(resolved[1], args) == want:
                failed = name if p.get("is_error") else None
    return failed

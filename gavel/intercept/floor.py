"""The structural floor (design 4.10): refusals no mode, shadow or bench included, can switch off.

Applied unconditionally at tool_batch entry and again on the final call in the innermost dispatch closure
(so transforms and human edits are covered). It is not an interceptor and cannot be shadowed."""

from __future__ import annotations

from typing import TYPE_CHECKING

from gavel.intercept.builtin.manifest_gate import unavailable_text
from gavel.policies import PolicyError, list_name, load_lists

if TYPE_CHECKING:
    from gavel.intercept.contract import ToolCall
    from gavel.tools.registry import ToolRegistry

WILDCARD_CHARS = frozenset("*?[]`")
_WILDCARD_TEXT = "* ? [ ] `"


def _wildcard(arg: str, name: str) -> tuple[str, str]:
    return "wildcard_target", (
        f"Argument '{arg}' of '{name}' must name exactly one service; "
        f"wildcard characters ({_WILDCARD_TEXT}) are not allowed."
    )


def validate_policy_refs(registry: ToolRegistry) -> None:
    """Every `deny: "@lists/<name>"` must name an existing list (PolicyError, at Pipeline construction)."""
    lists = load_lists()
    for key, m in registry.manifests.items():
        for arg, pol in m.args_policy.items():
            ref = pol.get("deny") if isinstance(pol, dict) else None
            if ref is None:
                continue
            name = list_name(ref)
            if name is None or name not in lists:
                raise PolicyError(f"{key[0]}/{key[1]} arg '{arg}': deny {ref!r} names no known list")


def floor_refusal(call: ToolCall, registry: ToolRegistry, *, visible_only: bool = True) -> tuple[str, str] | None:
    """(reason, model_message) if the call must not dispatch, else None. visible_only=False skips only the
    visibility half of the first check (harness rollback actions); an unknown tool is still refused."""
    name = call.name
    if visible_only:
        resolved = registry.resolve(name)
        key = resolved[0] if resolved is not None else None
    else:
        key = (call.server, name) if (call.server, name) in registry.definitions else None
    manifest = registry.manifest(key) if key is not None else None
    if key is None or manifest is None:
        return "tool_not_available", unavailable_text(registry, name)
    if registry.pin_status(key) != "ok":
        return "tool_definition_changed", (
            f"Tool '{name}' changed since it was reviewed; it cannot be called until the owner re-pins it."
        )
    policy = {a: p for a, p in manifest.args_policy.items() if isinstance(p, dict)}
    for arg, pol in policy.items():
        if pol.get("no_wildcards") and arg in call.args:
            v = call.args[arg]
            if not isinstance(v, str) or WILDCARD_CHARS & set(v):
                return _wildcard(arg, name)
    for arg, pol in policy.items():
        ref = pol.get("deny")
        if ref is None or arg not in call.args:
            continue
        v = call.args[arg]
        if not isinstance(v, str):
            return _wildcard(arg, name)
        members = load_lists().get(list_name(ref) or "", ())  # an unknown list never gets past construction
        if v.strip().casefold() in {m.casefold() for m in members}:
            return "critical_target", f"'{v}' is a protected system service; Gavel will not run '{name}' on it."
    return None

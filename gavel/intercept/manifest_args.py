"""ManifestArgsDecider (D3): a manifest's args_policy and args_rules.one_of as a policy decider.

Fail closed: a string over MAX_VALUE_LEN is never allowed and never reaches a regex, and values are typed strictly
(a bool is never an integer). `no_wildcards` and `deny` stay in the structural floor."""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from gavel.intercept.pdp import AuthzRequest, PolicyDecision
from gavel.policies import list_name
from gavel.policies.rules import MAX_VALUE_LEN

if TYPE_CHECKING:
    from gavel.policies import PolicyLists
    from gavel.tools.manifest import ArgPolicy, ToolManifest
    from gavel.tools.registry import ToolRegistry

_MISSING = object()


def _is_type(v: Any, type_: str) -> bool:
    if type_ == "integer":
        return type(v) is int
    if type_ == "number":
        return type(v) in (int, float) and math.isfinite(v)
    if type_ == "boolean":
        return type(v) is bool
    if type_ == "string":
        return isinstance(v, str)
    return False  # an unknown type never matches


def _is_number(v: Any) -> bool:
    return type(v) in (int, float)


def _same(v: Any, e: Any) -> bool:
    return type(v) is type(e) and v == e


def _deny_reason(a: str, p: ArgPolicy, v: Any, lists: PolicyLists) -> str | None:
    """The first failing deny check of one present argument, as its rule id, else None."""
    if p.type is not None and not _is_type(v, p.type):
        return f"arg_type:{a}"
    if isinstance(v, str) and len(v) > MAX_VALUE_LEN:
        return f"arg_too_long:{a}"
    if p.pattern is not None and not (isinstance(v, str) and re.fullmatch(p.pattern, v)):
        return f"arg_pattern:{a}"
    if p.enum is not None and not any(_same(v, e) for e in p.enum):
        return f"arg_enum:{a}"
    bounded = p.min is not None or p.max is not None
    if bounded and (not _is_number(v) or (p.min is not None and not v >= p.min) or (p.max is not None and not v <= p.max)):
        return f"arg_range:{a}"
    if p.allow is not None and not (isinstance(v, str) and v.casefold() in lists.folded(list_name(p.allow) or "")):
        return f"arg_not_allowed:{a}"
    return None


def _escalates(a: str, p: ArgPolicy, args: dict) -> str | None:
    v = args.get(a, _MISSING)
    if p.escalate_if_true is not None and (p.default if v is _MISSING else v) is True:
        return f"escalate_if_true:{a}"
    if p.escalate_if_matches is not None and v is not _MISSING and (  # a value the pattern cannot be tried on counts
        not isinstance(v, str) or len(v) > MAX_VALUE_LEN or re.search(p.escalate_if_matches, v, re.IGNORECASE)
    ):
        return f"escalate_if_matches:{a}"
    return None


def check_args(m: ToolManifest, args: dict, lists: PolicyLists) -> PolicyDecision:
    """Deny if any argument fails a check or one_of is not met, else escalate, else abstain. Absent arguments are
    judged as `default` for escalate_if_true only; the default is never injected into the args."""
    denies: list[str] = []
    escalates: list[str] = []
    for a in sorted(m.args_policy):
        p = m.args_policy[a]
        if a not in args:
            if p.required:
                denies.append(f"arg_required:{a}")
        elif (reason := _deny_reason(a, p, args[a], lists)) is not None:
            denies.append(reason)
        if (esc := _escalates(a, p, args)) is not None:
            escalates.append(esc)
    one_of = m.args_rules.one_of if m.args_rules is not None else []
    if one_of and sum(a in args for a in one_of) != 1:
        denies.append("one_of")
    if denies:
        return PolicyDecision("deny", tuple(denies), "; ".join(denies))
    if escalates:
        return PolicyDecision("escalate", tuple(escalates), "; ".join(escalates))
    return PolicyDecision("abstain")


class ManifestArgsDecider:
    id = "manifest_args"
    version = "1"

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def decide(self, req: AuthzRequest) -> PolicyDecision:
        server, _, tool = req.action.partition("::")
        m = self._registry.manifests.get((server, tool))
        if m is None:
            return PolicyDecision("deny", ("manifest_unknown",), f"no manifest for {req.action}")
        args = req.resource.get("args")
        if not isinstance(args, dict):
            return PolicyDecision("deny", ("arg_type:args",), "arguments must be an object")
        return check_args(m, args, self._registry.lists)

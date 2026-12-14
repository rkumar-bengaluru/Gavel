"""PolicyGate: the policy decision point at priority 60 (design 4.6, 10.6; plan D2).

Runs every decider in order and combines them deny-overrides. ManifestArgsDecider is always first unless given:
the gate's id enforces the manifest fields D26 maps to policy_gate, so no construction may leave it out. A decider
that raises makes the gate raise (the pipeline turns that into host_error); a decider that returns something other
than a PolicyDecision denies."""

from __future__ import annotations

from collections.abc import Sequence

from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Allow,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    Verdict,
)
from gavel.intercept.manifest_args import ManifestArgsDecider
from gavel.intercept.pdp import PolicyDecider, PolicyDecision, authz_request, combine
from gavel.policies.rules import YamlRulesDecider
from gavel.tools.registry import ToolRegistry


class PolicyGate:
    id = "policy_gate"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 60
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(
        self, registry: ToolRegistry, deciders: Sequence[PolicyDecider] | None = None, *, mode: Mode = "enforce"
    ) -> None:
        self.registry = registry
        self.mode: Mode = mode
        chain = tuple(deciders) if deciders is not None else (YamlRulesDecider(registry.rules, registry.lists),)
        if not any(isinstance(d, ManifestArgsDecider) for d in chain):  # D26: it enforces the manifest's args_policy
            chain = (ManifestArgsDecider(registry), *chain)  # fields, so a PolicyGate is never bound without it (M3)
        self.deciders: tuple[PolicyDecider, ...] = chain

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        req = authz_request(ctx.tool, ctx)
        decisions = []
        for d in self.deciders:
            decision = await d.decide(req)  # a raise propagates: host_error (design 4.5)
            if not isinstance(decision, PolicyDecision):
                return Deny("host_error:invalid_decision")
            decisions.append(decision)
        result = combine(decisions)
        rules = f"policy:{','.join(result.rule_ids)}"
        if result.effect == "deny":
            return Deny(rules, model_message=result.reason)
        if result.effect == "escalate":
            return Escalate(rules)
        if result.effect == "allow":
            return Allow()
        return None

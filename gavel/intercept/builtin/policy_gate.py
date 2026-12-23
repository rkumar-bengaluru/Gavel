"""PolicyGate: the policy decision point at priority 60 (design 4.6, 10.6; plan D2).

Runs every decider in order and combines them deny-overrides. ManifestArgsDecider is always first unless given:
the gate's id enforces the manifest fields D26 maps to policy_gate, so no construction may leave it out. A decider
that raises makes the gate raise (the pipeline turns that into host_error); a decider that returns something other
than a PolicyDecision denies.

External deciders (M3 C, `external`: an embedding app's) run after the built-ins, in the same combine. Each one's
input and decision are kept per call for gates.py to log on this gate's decision.made (pop_external); a decider
with `decide_at` (replay's ServedDecider) is asked by (step_id, call_id, occurrence) and never called. A combined
deny carrying obligation "halt" halts the run."""

from __future__ import annotations

from collections.abc import Sequence

from gavel.core.blobs import BlobStore
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Allow,
    Deny,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    Verdict,
)
from gavel.intercept.manifest_args import ManifestArgsDecider
from gavel.intercept.pdp import (
    AuthzRequest,
    PolicyDecider,
    PolicyDecision,
    authz_request,
    combine,
    decider_input,
    request_sha256,
    valid_decision,
)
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
        self, registry: ToolRegistry, deciders: Sequence[PolicyDecider] | None = None, *, mode: Mode = "enforce",
        external: Sequence[PolicyDecider] = (),
    ) -> None:
        self.registry = registry
        self.mode: Mode = mode
        chain = tuple(deciders) if deciders is not None else (YamlRulesDecider(registry.rules, registry.lists),)
        if not any(isinstance(d, ManifestArgsDecider) for d in chain):  # D26: it enforces the manifest's args_policy
            chain = (ManifestArgsDecider(registry), *chain)  # fields, so a PolicyGate is never bound without it (M3)
        self.deciders: tuple[PolicyDecider, ...] = chain
        self.external: tuple[PolicyDecider, ...] = tuple(external)
        if len({f"{d.id}@{d.version}" for d in self.external}) != len(self.external):  # one record and blob each
            raise ValueError("external policy deciders need distinct id@version")
        self._external: dict[str, list[dict]] = {}  # call id -> one record per external decider, for pop_external
        self._occurrences: dict[tuple[str | None, str], int] = {}  # (step_id, call_id) -> evaluations so far

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        req = authz_request(ctx.tool, ctx)
        decisions = []
        for d in self.deciders:
            decision = await d.decide(req)  # a raise propagates: host_error (design 4.5)
            if not isinstance(decision, PolicyDecision):
                return Deny("host_error:invalid_decision")
            decisions.append(decision)
        if self.external:
            external = await self._decide_external(ctx, req)
            if external is None:
                return Deny("host_error:invalid_decision")
            decisions.extend(external)
        result = combine(decisions)
        rules = f"policy:{','.join(result.rule_ids)}"
        if result.effect == "deny":
            if "halt" in result.obligations:  # combine carries every denying decision's obligations
                return Halt(rules)
            return Deny(rules, model_message=result.reason)
        if result.effect == "escalate":
            return Escalate(rules)
        if result.effect == "allow":
            return Allow()
        return None

    async def _decide_external(self, ctx: InterceptContext, req: AuthzRequest) -> list[PolicyDecision] | None:
        """The external decisions, None if one is invalid. Each outcome, a raise or an invalid result included, is
        recorded for decision.made, so replay reproduces it; a timed-out evaluation records nothing."""
        assert ctx.tool is not None
        key = (ctx.step_id, ctx.tool.id)
        n = self._occurrences[key] = self._occurrences.get(key, -1) + 1
        records: list[dict] = []  # stored at each exit, never on a timeout's cancel (replay serves that, never asks)
        out = []
        for d in self.external:
            at = getattr(d, "decide_at", None)
            try:
                decision = await (at((*key, n), req) if at is not None else d.decide(req))
            except Exception as exc:  # recorded, then re-raised: the pipeline makes it host_error (design 4.5)
                self._external[ctx.tool.id] = [*records, _failure(d, req, "raised", exception=type(exc).__name__)]
                raise
            if not valid_decision(decision):
                self._external[ctx.tool.id] = [*records, _failure(d, req, "invalid_decision")]
                return None
            out.append(decision)
            records.append(_record(d, req, decision))
        self._external[ctx.tool.id] = records
        return out

    def pop_external(self, call_id: str, blobs: BlobStore) -> tuple[dict, dict]:
        """(payload, blobs) for this call's decision.made: the external records and each decider's input as a blob.
        Both empty with no external decider, so such a run logs what it always did."""
        records = self._external.pop(call_id, None)
        if not records:
            return {}, {}
        return ({"external": [{k: v for k, v in r.items() if k != "input"} for r in records]},
                {f"policy_input:{r['decider']}": blobs.put_json(r["input"]) for r in records})


def _failure(d: PolicyDecider, req: AuthzRequest, error: str, **extra: str) -> dict:
    return {"decider": f"{d.id}@{d.version}", "request_sha256": request_sha256(req), "error": error, **extra,
            "input": decider_input(req)}


def _record(d: PolicyDecider, req: AuthzRequest, decision: PolicyDecision) -> dict:
    return {"decider": f"{d.id}@{d.version}", "request_sha256": request_sha256(req), "effect": decision.effect,
            "rule_ids": list(decision.rule_ids), "reason": decision.reason,
            "obligations": list(decision.obligations), "input": decider_input(req)}

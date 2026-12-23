"""The policy decision point protocol (design 10.6): the request, the decision, the decider and deny-overrides."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

from gavel.core.canon import sha256_hex

if TYPE_CHECKING:
    from gavel.intercept.contract import InterceptContext, Principal, ToolCall
    from gavel.intercept.history import HistoryView

Effect = Literal["allow", "deny", "escalate", "abstain"]
_PRECEDENCE: tuple[Effect, ...] = ("deny", "escalate", "allow")


@dataclass(frozen=True)
class AuthzRequest:
    principal: Principal
    action: str  # "windows-admin-mcp::services_stop"
    resource: dict  # {"category": ..., "args": {...}}
    context: dict  # risk, reversibility, args_hash, run_mode
    history: HistoryView | None


@dataclass(frozen=True)
class PolicyDecision:
    effect: Effect
    rule_ids: tuple[str, ...] = ()
    reason: str = ""
    obligations: tuple[str, ...] = ()


class PolicyDecider(Protocol):
    id: str
    version: str

    async def decide(self, req: AuthzRequest) -> PolicyDecision: ...


def valid_decision(d: Any) -> bool:
    """A PolicyDecision of a known effect with str rule ids and obligations (a sequence, never one str) and a str or
    None reason: what an external decider must return, and a served entry must rebuild (M3 C, a trust boundary)."""
    return isinstance(d, PolicyDecision) and d.effect in get_args(Effect) and isinstance(d.reason, str | None) \
        and all(isinstance(x, tuple | list) and all(isinstance(v, str) for v in x) for x in (d.rule_ids, d.obligations))


def combine(decisions: Sequence[PolicyDecision]) -> PolicyDecision:
    """Deny overrides escalate overrides allow; no decision at all abstains. The winner carries the rule ids of
    every decision of its effect, in decider order, and their reasons joined with "; " (P8)."""
    for effect in _PRECEDENCE:
        won = [d for d in decisions if d.effect == effect]
        if won:
            return PolicyDecision(
                effect,
                tuple(r for d in won for r in d.rule_ids),
                "; ".join(d.reason for d in won if d.reason),
                tuple(o for d in won for o in d.obligations),
            )
    return PolicyDecision("abstain")


def authz_request(call: ToolCall, ctx: InterceptContext) -> AuthzRequest:
    m = call.manifest
    return AuthzRequest(
        principal=ctx.principal,
        action=f"{call.server}::{call.name}",
        resource={"category": m.category, "args": call.args},
        context={"risk": m.risk, "reversibility": m.reversibility, "args_hash": call.args_hash, "run_mode": ctx.mode},
        history=ctx.history,
    )


def decider_input(req: AuthzRequest) -> dict:
    """What an external decider is recorded as seeing (M3 C ruling 2): no run_mode, host, elevation or session, so
    live and replay hash alike."""
    context = {k: v for k, v in req.context.items() if k != "run_mode"}
    return {"principal": req.principal.user, "action": req.action, "resource": req.resource, "context": context}


def request_sha256(req: AuthzRequest) -> str:
    return sha256_hex(decider_input(req))

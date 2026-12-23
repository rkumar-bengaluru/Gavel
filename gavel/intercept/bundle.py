"""Required interceptor bundle and the startup check (design 4.5, 4.9)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Literal

from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.budget import BudgetGate
from gavel.intercept.builtin.ledger_gate import LedgerGate
from gavel.intercept.builtin.manifest_gate import ManifestGate
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.builtin.rollback import RollbackWrap
from gavel.intercept.builtin.settle_verify import SettleVerifyWrap
from gavel.intercept.builtin.snapshot import SnapshotWrap
from gavel.intercept.builtin.target_resolve import TargetResolve
from gavel.intercept.builtin.tool_pin import ToolPin
from gavel.intercept.builtin.wam_config import WamConfigGate
from gavel.intercept.contract import Interceptor
from gavel.intercept.elevation import ElevationDecider
from gavel.intercept.manifest_args import ManifestArgsDecider
from gavel.policies.rules import YamlRulesDecider

if TYPE_CHECKING:
    from gavel.change.types import ChangeExecutor
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.pdp import PolicyDecider
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

# The required bundle (design 4.5); policy_gate joined in M4b-1 (plan D2), target_resolve in Task 8 (D7).
REQUIRED_BUNDLE: dict[str, type] = {
    "manifest_gate": ManifestGate,
    "tool_pin": ToolPin,
    "arg_validate": ArgValidate,
    "target_resolve": TargetResolve,
    "policy_gate": PolicyGate,
    "approval_gate": ApprovalGate,
    "budget": BudgetGate,
    "ledger": LedgerGate,
    "snapshot": SnapshotWrap,
    "rollback": RollbackWrap,
    "settle_verify": SettleVerifyWrap,
}
# Required, in enforce mode, whenever a windows-admin-mcp server is configured (design 5.7).
WAM_SERVER = "windows-admin-mcp"
WAM_REQUIRED = "wam_config"


class BundleMissing(Exception):
    def __init__(self, missing: Iterable[str]) -> None:
        self.missing = sorted(missing)
        super().__init__(f"required interceptors missing: {', '.join(self.missing)}")


def check_bundle(
    interceptors: Iterable[Interceptor],
    run_mode: Literal["live", "replay", "bench"],
    servers: Iterable[ServerSpec] = (),
) -> None:
    """Absent or "off" is always missing; "shadow" is missing in a live run, allowed in replay/bench (4.9).
    With windows-admin-mcp configured, wam_config is also required, and only enforce counts."""
    by_id = {i.id: i for i in interceptors}
    missing = []
    for rid, cls in REQUIRED_BUNDLE.items():
        i = by_id.get(rid)
        if i is None or not (isinstance(i, cls) and i.version == cls.version) or i.mode == "off" or (i.mode == "shadow" and run_mode == "live"):
            missing.append(rid)
    if any(s.name == WAM_SERVER for s in servers):
        wam = by_id.get(WAM_REQUIRED)
        if wam is None or wam.mode != "enforce":
            missing.append(WAM_REQUIRED)
    if missing:
        raise BundleMissing(missing)


def required_interceptors(
    registry: ToolRegistry, budgets: Budgets, state: BudgetState, executor: ChangeExecutor, *,
    deciders: Sequence[PolicyDecider] = (),
) -> list[Interceptor]:
    """The required built-ins and WamConfigGate (it abstains unless windows-admin-mcp is configured), enforcing.
    Pass the Pipeline the same registry (every gate and the calls it resolves must agree), the same executor
    (LedgerGate reads its ledger, the safe-change wraps drive it; the Pipeline refuses another, C10) and the loop the same BudgetState (the loop
    updates it). `deciders` are the embedding app's external policy deciders (M3 C), after the built-ins."""
    return [
        ManifestGate(registry),
        ToolPin(registry),
        ArgValidate(registry, executor=executor),  # D13: it reads the inventory the batch prefetched
        TargetResolve(executor, registry),
        # D25: the elevation decider is third; a PolicyGate built elsewhere without it has the precheck's backstop.
        PolicyGate(registry, [ManifestArgsDecider(registry), YamlRulesDecider(registry.rules, registry.lists),
                              ElevationDecider(executor)], external=deciders),
        ApprovalGate(registry),
        BudgetGate(budgets, state),
        LedgerGate(executor),
        SnapshotWrap(executor),
        RollbackWrap(executor),
        SettleVerifyWrap(executor),
        WamConfigGate(),
    ]

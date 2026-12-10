"""Required interceptor bundle and the startup check (design 4.5, 4.9)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.budget import BudgetGate
from gavel.intercept.builtin.manifest_gate import ManifestGate
from gavel.intercept.builtin.tool_pin import ToolPin
from gavel.intercept.builtin.wam_config import WamConfigGate
from gavel.intercept.contract import Interceptor

if TYPE_CHECKING:
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

# M3 adds these members (design 4.5) as they land: ledger, policy_gate, snapshot, settle_verify, rollback.
# The constant never lists an interceptor that does not exist yet.
REQUIRED_BUNDLE_M2 = frozenset({"manifest_gate", "tool_pin", "arg_validate", "approval_gate", "budget"})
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
    for rid in REQUIRED_BUNDLE_M2:
        i = by_id.get(rid)
        if i is None or i.mode == "off" or (i.mode == "shadow" and run_mode == "live"):
            missing.append(rid)
    if any(s.name == WAM_SERVER for s in servers):
        wam = by_id.get(WAM_REQUIRED)
        if wam is None or wam.mode != "enforce":
            missing.append(WAM_REQUIRED)
    if missing:
        raise BundleMissing(missing)


def required_interceptors(registry: ToolRegistry, budgets: Budgets, state: BudgetState) -> list[Interceptor]:
    """The five M2 built-ins and WamConfigGate (it abstains unless windows-admin-mcp is configured), enforcing.
    Pass the Pipeline the same registry (every gate and the calls it resolves must agree) and the loop the same
    BudgetState (the loop updates it)."""
    return [
        ManifestGate(registry),
        ToolPin(registry),
        ArgValidate(registry),
        ApprovalGate(registry),
        BudgetGate(budgets, state),
        WamConfigGate(),
    ]

"""Required interceptor bundle and the startup check (design 4.5, 4.9)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Literal

from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.budget import BudgetGate
from gavel.intercept.builtin.manifest_gate import ManifestGate
from gavel.intercept.builtin.tool_pin import ToolPin, compute_pins
from gavel.intercept.contract import Interceptor

if TYPE_CHECKING:
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.models.base import ToolSpec
    from gavel.tools.manifest import ToolManifest

# M3 adds these members (design 4.5) as they land: ledger, policy_gate, snapshot, settle_verify, rollback.
# The constant never lists an interceptor that does not exist yet.
REQUIRED_BUNDLE_M2 = frozenset({"manifest_gate", "tool_pin", "arg_validate", "approval_gate", "budget"})


class BundleMissing(Exception):
    def __init__(self, missing: Iterable[str]) -> None:
        self.missing = sorted(missing)
        super().__init__(f"required interceptors missing: {', '.join(self.missing)}")


def check_bundle(interceptors: Iterable[Interceptor], run_mode: Literal["live", "replay", "bench"]) -> None:
    """Absent or "off" is always missing; "shadow" is missing in a live run, allowed in replay/bench (4.9)."""
    by_id = {i.id: i for i in interceptors}
    missing = []
    for rid in REQUIRED_BUNDLE_M2:
        i = by_id.get(rid)
        if i is None or i.mode == "off" or (i.mode == "shadow" and run_mode == "live"):
            missing.append(rid)
    if missing:
        raise BundleMissing(missing)



def required_interceptors(
    manifests: Mapping[str, ToolManifest], specs: Sequence[ToolSpec], budgets: Budgets, state: BudgetState
) -> list[Interceptor]:
    """The five M2 built-ins, enforcing. Pass the Pipeline the same manifests object (ManifestGate and the
    manifests attached to calls must agree) and the loop the same BudgetState (the loop updates it)."""
    by_name = {s.name: s for s in specs}
    return [
        ManifestGate(manifests),  # type: ignore[arg-type]
        ToolPin(compute_pins(specs), current=by_name),
        ArgValidate(by_name),
        ApprovalGate(),
        BudgetGate(budgets, state),
    ]

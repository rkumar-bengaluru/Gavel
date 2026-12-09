"""Required interceptor bundle and the startup check (design 4.5, 4.9)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from gavel.intercept.contract import Interceptor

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

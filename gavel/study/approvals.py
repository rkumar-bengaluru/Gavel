"""BenchApprovalPort: the bench's stand-in for the human, who does not sit at a bench run (M6 D15; Owner question 7).

It approves a card only when the card is a `pre_execution` card for `services_start` or `services_stop`, offers
approve, and every one of its reasons is in `BENCH_APPROVABLE`: exactly the strings ApprovalGate and PolicyGate emit
for those two tools over the `catalogue_basic` services (PolicyGate builds its strings at run time from the rule ids,
so tests/unit/test_bench_approvals.py derives the set by evaluating both gates and asserts equality; P25). Every other
card is rejected: a pick or clarification (`pick_target:`, `clarify:`), which is also counted as a human-pick
deferral; a host error (`cards._reason_text` shows it as a sentence, which is in no allow-list) or a
`semantic_transform:` reason; any other reason; and every post-execution card.
Approving never edits the arguments. It refuses to exist unless every server is WinSim (F16): it is never the
approver of a real machine."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from gavel.approval.port import ApprovalDecision
from gavel.intercept.contract import PICK_PREFIXES

if TYPE_CHECKING:
    from gavel.intercept.contract import ApprovalCard
    from gavel.tools.servers import ServerSpec

BENCH_APPROVABLE: frozenset[str] = frozenset({
    "destructive tool",  # ApprovalGate, services_stop
    "policy:R-destructive-requires-human",  # PolicyGate, services_stop
    "policy:escalate_if_true:force,R-destructive-requires-human",  # PolicyGate, services_stop with force: true
})
BENCH_TOOLS = frozenset({"services_start", "services_stop"})
APPROVER = "bench:allowlist"


class BenchApprovalPort:
    def __init__(self, servers: Sequence[ServerSpec], deferrals: list[str]) -> None:
        impls = sorted({s.impl for s in servers})
        if not servers or impls != ["winsim"]:
            raise ValueError(f"BenchApprovalPort answers only for servers of impl winsim, not {impls or 'no server'}")
        self.deferrals = deferrals  # "<tool>: <reason>" per rejected pick or clarification card
        self.rejected: list[tuple[str, tuple[str, ...]]] = []  # (tool, reasons) per rejected card

    def approvable(self, card: ApprovalCard) -> bool:
        return (card.kind == "pre_execution" and card.tool in BENCH_TOOLS and "approve" in card.options
                and bool(card.reasons) and all(r in BENCH_APPROVABLE for r in card.reasons))

    async def request(self, card: ApprovalCard) -> ApprovalDecision:
        if self.approvable(card):
            return ApprovalDecision("approve", APPROVER)
        self.rejected.append((card.tool, tuple(card.reasons)))
        picks = [r for r in card.reasons if r.startswith(PICK_PREFIXES)]
        if picks:
            self.deferrals.append(f"{card.tool}: {', '.join(picks)}")
        return ApprovalDecision("reject", APPROVER)

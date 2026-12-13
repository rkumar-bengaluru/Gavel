"""The unknown-outcome ledger and harness-minted intent keys (design 6.8, 6.9).

WAM's gated tools take two calls (the request returns a confirmationId; confirm_action executes it), and "WAM
holds a request" and "WAM may have executed" need opposite recovery, so the ledger tracks both phases. Every
entry opens at `requested` (B5) and moves only along TRANSITIONS; anything else raises LedgerError. The ledger
lives in memory and in the log (ledger.opened / ledger.advanced / ledger.reconciled); the persisted
ledger.sqlite is M4.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal, Protocol, get_args

from gavel.core import kinds
from gavel.core.canon import sha256_hex

LedgerState = Literal[
    "requested", "wam_pending", "dispatched", "verified", "mismatch", "rolled_back", "unknown", "cancelled", "expired"
]
Outcome = Literal["verified", "mismatch", "rolled_back", "unknown"]
OPEN: frozenset[str] = frozenset({"requested", "wam_pending", "dispatched", "unknown"})
# 6.8's phases, plus confirm_expired: the evidence (WAM answered the confirm "not found or expired") that is the
# only thing that may move a dispatched entry to expired.
FailurePhase = Literal["pre_dispatch", "mid_mutation", "post_commit_pre_ack", "confirm_expired"]
PHASES: frozenset[str] = frozenset(get_args(FailurePhase))

# Second review C8. requested/wam_pending -> unknown exist only for abandon and the exception path of the
# executor's dispatch (Task 12b). dispatched -> expired only with failure_phase confirm_expired: WAM answered the
# confirm "not found or expired", so nothing executed (Task 12a); no other path (a WAM restart included) may expire
# an entry that may have executed. expired -> requested is legal once per entry (the re-request).
TRANSITIONS: dict[str, frozenset[str]] = {
    "requested": frozenset({"wam_pending", "dispatched", "cancelled", "expired", "unknown"}),
    "wam_pending": frozenset({"dispatched", "cancelled", "expired", "unknown"}),
    "expired": frozenset({"requested"}),
    "dispatched": frozenset({"verified", "mismatch", "unknown", "expired"}),
    "unknown": frozenset({"verified", "mismatch"}),
    "mismatch": frozenset({"rolled_back"}),
    "verified": frozenset(),
    "rolled_back": frozenset(),
    "cancelled": frozenset(),
}


class LedgerError(Exception):
    """An illegal ledger transition, an unknown key or an identical intent already open."""


def intent_key(origin_run_id: str, tool: str, args: dict, approval_id: str | None) -> str:
    """sha256(JCS({run_id, tool, args, approval_id})). The harness mints it at dispatch, never the model (6.8);
    replay passes the recorded run id (D9)."""
    return sha256_hex({"run_id": origin_run_id, "tool": tool, "args": args, "approval_id": approval_id})


@dataclass
class LedgerEntry:
    intent_key: str
    call_id: str
    server: str
    tool: str
    args_hash: str
    target: str | None
    state: str
    failure_phase: FailurePhase | None = None
    late: bool = False

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class CallLike(Protocol):
    """What the ledger reads of a gated call (gavel.intercept.contract.ToolCall; core imports no intercept)."""

    id: str
    server: str
    name: str
    args: dict
    args_hash: str


class LedgerHook(Protocol):
    """One entry's ledger, as the Dispatcher sees it: it can only advance that entry. key is the entry's intent
    key, which the Dispatcher checks against the one it computes for the call's tool.dispatched."""

    @property
    def key(self) -> str: ...

    async def advance(self, to: LedgerState, *, failure_phase: FailurePhase | None = None) -> None: ...

    def mark_sent(self) -> None:
        """The Dispatcher is about to write the entry's first tool.dispatched: from here something may be on the
        wire, so a failure can no longer be called pre_dispatch (whatever the entry's state)."""
        ...


class _Hook:
    def __init__(self, ledger: Ledger, key: str) -> None:
        self._ledger = ledger
        self._intent = key

    @property
    def key(self) -> str:
        return self._intent

    async def advance(self, to: LedgerState, *, failure_phase: FailurePhase | None = None) -> None:
        await self._ledger.advance(self._intent, to, failure_phase=failure_phase)

    def mark_sent(self) -> None:
        self._ledger.mark_sent(self._intent)


class Ledger:
    def __init__(self, append: Callable[[str, dict], Awaitable[Any]]) -> None:
        """append(kind, payload) writes one harness event (the executor binds Pipeline.append)."""
        self._append = append
        self._entries: list[LedgerEntry] = []  # every entry ever opened, in order (the report's order)
        self._by_key: dict[str, LedgerEntry] = {}  # the latest entry per intent key
        self._rerequested: set[int] = set()  # ids of entries that used their one expired -> requested
        self._sent: set[int] = set()  # ids of entries whose first tool.dispatched the Dispatcher began to write

    def _get(self, key: str) -> LedgerEntry:
        entry = self._by_key.get(key)
        if entry is None:
            raise LedgerError(f"no ledger entry for intent {key}")
        return entry

    def entry(self, key: str) -> LedgerEntry | None:
        """The latest entry of `key`, if any (read-only use: change it only through advance and close)."""
        return self._by_key.get(key)

    def mark_sent(self, key: str) -> None:
        self._sent.add(id(self._get(key)))

    def was_sent(self, key: str) -> bool:
        """Whether a tool.dispatched was (or was being) written for the entry of `key`: past that, nothing about
        the entry is pre_dispatch."""
        entry = self._by_key.get(key)
        return entry is not None and id(entry) in self._sent

    def __len__(self) -> int:
        """How many entries were ever opened (cancelled and expired ones included)."""
        return len(self._entries)

    def hook(self, key: str) -> LedgerHook:
        """A LedgerHook bound to the entry of `key` (what Dispatcher.call is given)."""
        self._get(key)
        return _Hook(self, key)

    async def open(self, key: str, call: CallLike, *, target: str | None = None) -> LedgerEntry:
        """Open an entry at `requested` (B5). An identical intent that is still open raises. `target` is the
        resource the executor names from the call's scope (M4b-1 F7: `task:<path><name>`, `process:<pid>@<start>`);
        None keeps the call's `name` argument, so a service entry is unchanged."""
        old = self._by_key.get(key)
        if old is not None and old.state in OPEN:
            raise LedgerError(f"intent {key} is already open ({old.state})")
        if target is None:
            target = call.args.get("name") if isinstance(call.args, dict) else None
        entry = LedgerEntry(key, call.id, call.server, call.name, call.args_hash,
                            target if isinstance(target, str) else None, "requested")
        await self._append(kinds.LEDGER_OPENED, {
            "intent_key": key, "call_id": entry.call_id, "server": entry.server, "tool": entry.tool,
            "args_hash": entry.args_hash, "target": entry.target, "state": "requested",
        })
        self._entries.append(entry)
        self._by_key[key] = entry
        return entry

    def _check(self, entry: LedgerEntry, to: str, failure_phase: str | None) -> None:
        if failure_phase is not None and failure_phase not in PHASES:
            raise LedgerError(f"unknown failure phase {failure_phase!r}")
        if to == entry.state == "dispatched" and failure_phase == "mid_mutation":
            return  # the confirm got no answer: the entry stays dispatched and records its failure phase
        if to not in TRANSITIONS.get(entry.state, frozenset()):
            raise LedgerError(f"illegal ledger transition {entry.state} -> {to}")
        if entry.state == "dispatched" and to == "expired" and failure_phase != "confirm_expired":
            raise LedgerError("a dispatched entry expires only on WAM's confirm_expired answer")
        if entry.state == "expired" and to == "requested" and id(entry) in self._rerequested:
            raise LedgerError("an expired entry is re-requested only once")

    async def advance(self, key: str, to: LedgerState, *, failure_phase: FailurePhase | None = None) -> None:
        """Move the entry along TRANSITIONS and write ledger.advanced{intent_key, from, to, failure_phase}."""
        entry = self._get(key)
        self._check(entry, to, failure_phase)
        frm = entry.state
        await self._append(kinds.LEDGER_ADVANCED, {"intent_key": key, "from": frm, "to": to,
                                                   "failure_phase": failure_phase})
        entry.state = to
        if frm == "expired" and to == "requested":
            self._rerequested.add(id(entry))
            entry.failure_phase = None  # a fresh request: the expiry is history, in the log
        if failure_phase is not None:
            entry.failure_phase = failure_phase

    async def close(self, key: str, outcome: Outcome, *, late: bool = False) -> None:
        """Reconcile the entry with a verification outcome: ledger.reconciled{intent_key, outcome, late,
        failure_phase}. `unknown` stays open. A late `verified` of an entry whose failure phase is mid_mutation
        is the lost ack: its failure phase becomes post_commit_pre_ack (6.8)."""
        entry = self._get(key)
        if outcome not in ("verified", "mismatch", "rolled_back", "unknown"):
            raise LedgerError(f"not a reconcile outcome: {outcome!r}")
        self._check(entry, outcome, None)
        phase = entry.failure_phase
        if outcome == "verified" and late and phase == "mid_mutation":
            phase = "post_commit_pre_ack"
        await self._append(kinds.LEDGER_RECONCILED, {"intent_key": key, "outcome": outcome, "late": late,
                                                     "failure_phase": phase})
        entry.state, entry.failure_phase, entry.late = outcome, phase, late

    def open_for(self, server: str, tool: str, args_hash: str) -> LedgerEntry | None:
        """The open entry of an identical call, if any."""
        return next((e for e in self._entries if e.state in OPEN and (e.server, e.tool, e.args_hash) ==
                     (server, tool, args_hash)), None)

    def open_on_target(self, server: str, target: str) -> list[LedgerEntry]:
        """Every open entry on the same resource (args["name"], case-insensitive), oldest first."""
        want = target.casefold()
        return [e for e in self._entries if e.state in OPEN and e.server == server and e.target is not None
                and e.target.casefold() == want]

    def open_for_target(self, server: str, target: str) -> LedgerEntry | None:
        """An open entry on the same resource (args["name"], case-insensitive), if any."""
        want = target.casefold()
        return next((e for e in self._entries if e.state in OPEN and e.server == server and e.target is not None
                     and e.target.casefold() == want), None)

    def report(self) -> dict[str, list[dict[str, Any]]]:
        """The final report's three lists (6.9, B9): verified; unverified (mismatch, rolled_back: the requested
        change is not in place); unknown (every open state). cancelled and expired executed nothing."""
        out: dict[str, list[dict[str, Any]]] = {"verified": [], "unverified": [], "unknown": []}
        for e in self._entries:
            if e.state == "verified":
                out["verified"].append(e.to_json())
            elif e.state in ("mismatch", "rolled_back"):
                out["unverified"].append(e.to_json())
            elif e.state in OPEN:
                out["unknown"].append(e.to_json())
        return out

"""The ChangeExecutor seam's types (design 4.11): what preview, snapshot, dispatch, verify, rollback and receipt
hand back, the ports the Pipeline binds, and the settle clock.

Nothing here reaches a server: an executor reads and acts only through the ExecutorPorts the Pipeline binds.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from gavel.change.inventory import InventoryKind, InventoryRow
    from gavel.core.events import Event
    from gavel.core.ledger import Ledger
    from gavel.intercept.contract import ApprovalToken, Finding, ToolCall, TransportResult
    from gavel.tools.manifest import ToolKey


@dataclass(frozen=True)
class Preview:
    """The state-derived preview (design 6.2). hash = sha256_hex(facts)."""

    facts: dict
    text: str
    undo: tuple[str, ...]
    hash: str

    def to_json(self) -> dict:
        return {"facts": self.facts, "text": self.text, "undo": list(self.undo), "hash": self.hash}


@dataclass(frozen=True)
class InverseAction:
    """One derived inverse action: a tool on the call's server, or (harness_action set, M4b-1 D12) a harness action,
    sent to gavel/change/actions.py::harness_action_key; its `tool` is then the action's name."""

    tool: str
    args: dict
    harness_action: str | None = None

    def to_json(self) -> dict:
        out = {"tool": self.tool, "args": dict(self.args)}
        return out if self.harness_action is None else {**out, "harness_action": self.harness_action}


@dataclass(frozen=True)
class SnapshotRef:
    """One capture of the scope (design 6.3). ref is the sha256 of the snapshot blob; scope maps each resource
    to its probed fields; the inverse is derived before execution."""

    ref: str
    scope: dict[str, dict]
    inverse: tuple[InverseAction, ...]
    reversible: bool
    recovery: dict
    triggers: list


@dataclass(frozen=True)
class DispatchResult:
    transport: TransportResult
    dispatched_seq: int
    intent_key: str
    ledger_state: str
    snapshot: SnapshotRef | None = None  # the capture SnapshotWrap took for this call (None: no snapshot)


@dataclass(frozen=True)
class RollbackResult:
    actions: tuple[InverseAction, ...]
    verified: bool
    finding: Finding | None


@dataclass(frozen=True)
class Receipt:
    """The receipt to the model (design 6.6)."""

    call: str
    outcome: str
    certainty: str
    state_check: str
    harness_action: str
    recovery_tools: tuple[str, ...]
    you_may: str

    def to_json(self) -> dict:
        return {
            "gavel_receipt": {
                "call": self.call,
                "outcome": self.outcome,
                "certainty": self.certainty,
                "state_check": self.state_check,
                "harness_action": self.harness_action,
                "recovery_tools": list(self.recovery_tools),
                "you_may": self.you_may,
            }
        }


class HarnessAction(Protocol):
    """Pipeline._harness_action: one rollback action of rollback_of, under a rollback ticket (Task 13b)."""

    async def __call__(
        self, call: ToolCall, *, step_id: str | None, rollback_of: ToolCall
    ) -> tuple[TransportResult, int]: ...


@dataclass(frozen=True)
class ExecutorPorts:
    """What the Pipeline lends an executor at bind time.

    read: a probe read (Dispatcher.harness_read, reason "probe"). act(call, *, step_id, rollback_of): a harness
    action (a rollback action of rollback_of, Task 13b) under a rollback ticket, through the executor's dispatch.
    append: Pipeline.append. put_blob: the run's BlobStore.put_json (returns the blob's sha256). put_bytes: its
    BlobStore.put, for raw text such as a traceback (stored as wraps and gates store one).
    origin_run_id: the run id intent keys use (the recorded one in replay, D9). run_dir: the run's folder, which the
    persisted ledger records per entry (M4b-1 D18, D19: where the owner lock and the snapshot blobs are)."""

    read: Callable[[ToolKey, dict], Awaitable[TransportResult]]
    act: HarnessAction
    append: Callable[..., Awaitable[Event | None]]
    put_blob: Callable[[Any], str]
    put_bytes: Callable[[bytes], str]
    origin_run_id: str
    run_dir: Path | None = None


class ShadowWrite(Exception):
    """A shadowed member asked for a state-changing step (snapshot, dispatch, rollback): refused before any I/O."""


class ProbeError(Exception):
    """A probe failed: an error or non-returned result, unparsable text, an unknown enum or a refused read.

    outcome is the read's transport outcome: "returned" when the server answered (an error text, bad JSON, an
    unknown enum), else the transport's (timeout, server_exited, ...) or "refused". Settle treats anything but
    "returned" as the probe being unavailable (design 6.5, Task 11)."""

    def __init__(self, probe: str, name: str, text: str, *, outcome: str = "returned") -> None:
        super().__init__(f"probe {probe}({name!r}) failed: {text}")
        self.probe = probe
        self.name = name
        self.text = text
        self.outcome = outcome


class TemplateError(Exception):
    """A manifest template outside the fixed grammar (gavel/change/templates.py), or a value it lacks."""


class SettleClock(Protocol):
    def now(self) -> float: ...

    async def sleep(self, s: float) -> None: ...


class MonotonicClock:
    """The live settle clock. Non-live tests pass a ManualClock shared with WinSim; replay a RecordedClock."""

    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, s: float) -> None:
        await asyncio.sleep(s)


class ReplayNeedsRecordedClock:
    """The default settle clock of a replay Pipeline built without executor=: it refuses every reading, so a
    replay never settles on MonotonicClock (real sleeps, unrecorded readings). Pass ReplayChangeExecutor."""

    def now(self) -> float:
        raise RuntimeError("a replay settles only on the recorded clock: pass executor=ReplayChangeExecutor(...)")

    async def sleep(self, s: float) -> None:
        raise RuntimeError("a replay settles only on the recorded clock: pass executor=ReplayChangeExecutor(...)")


class ChangeExecutor(Protocol):
    """Owns preview, snapshot, execution, verification, rollback and the receipt for one mutating call
    (design 4.11). Per-call state is keyed by (step_id, call.id) (C7), and every event it writes carries step_id."""

    authority: Literal["gavel", "broker"]

    def bind(self, ports: ExecutorPorts) -> None: ...

    def fingerprint(self) -> dict: ...

    async def preview(self, call: ToolCall, *, step_id: str | None) -> Preview: ...

    def cached_preview(self, step_id: str | None, call_id: str, args_hash: str) -> Preview | None: ...

    def settle_elapsed(self, step_id: str | None, call_id: str) -> float | None: ...

    async def snapshot(
        self, call: ToolCall, preview: Preview | None, *, step_id: str | None, shadow: bool = False
    ) -> SnapshotRef: ...

    @property
    def ledger(self) -> Ledger:
        """The run's unknown-outcome ledger (design 6.8), created at bind."""
        ...

    def snapshot_for(self, step_id: str | None, call_id: str) -> SnapshotRef | None: ...

    async def dispatch(
        self, call: ToolCall, token: ApprovalToken | None, snap: SnapshotRef | None, send: Any, *,
        step_id: str | None, shadow: bool = False,
    ) -> DispatchResult: ...

    def dispatched_for(self, step_id: str | None, call_id: str) -> DispatchResult | None: ...

    async def close_by_class(self, call: ToolCall, d: DispatchResult, *, step_id: str | None) -> bool: ...

    def held_snapshot(self, call: ToolCall) -> tuple[bool, SnapshotRef | None]: ...

    async def abandon(self, step_id: str | None, call_id: str) -> None: ...

    async def verify(
        self, call: ToolCall, dispatched: DispatchResult, snap: SnapshotRef | None, *, step_id: str | None,
        shadow: bool = False,
    ) -> Finding: ...

    async def rollback(
        self, call: ToolCall, finding: Finding, snap: SnapshotRef | None, *, step_id: str | None, shadow: bool = False
    ) -> RollbackResult: ...

    async def receipt(
        self, call: ToolCall, finding: Finding, rb: RollbackResult | None, *, step_id: str | None
    ) -> Receipt: ...

    async def record_failure(self, call: ToolCall, stage: str, exc: BaseException, *, step_id: str | None) -> None:
        ...

    # The live inventory (M6 D13; gavel/change/inventory.py): the batch prefetches it, ArgValidate reads the cache.
    async def prefetch(self, kind: InventoryKind, step_id: str | None) -> None: ...

    async def inventory(self, kind: InventoryKind, step_id: str | None) -> tuple[InventoryRow, ...]: ...

    def cached_inventory(self, kind: InventoryKind, step_id: str | None) -> tuple[InventoryRow, ...]: ...

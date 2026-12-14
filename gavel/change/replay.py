"""ReplayChangeExecutor (design 4.11, plan D7): the in-process executor's logic on the recorded clock.

The probe reads need nothing here: they are harness reads, which replay's RecordedTransport serves through the
real Dispatcher like every other transport call; the recorded servers (`servers`) pick the probe server live
used (M4a Task 3). What the executor adds is its clock: every reading it took live is logged (`clock_reads` of
settle.polled and verification.completed, Task 11) and served back in order, and `sleep` returns at once.
Its authority and fingerprint are the recorded config.port.executor.

Crash inheritance (M4b-1 D19) never opens the store here: the entries the live run inherited, and their args and
snapshot blobs, come from the recording's ledger.opened events that carry inherited_from (recorded_blobs).
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.probes import McpProbes, Probes
from gavel.core import kinds
from gavel.core.canon import canonical
from gavel.core.ledger_store import StoredEntry
from gavel.intercept.contract import ReplayDivergence

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

_CLOCK_KINDS = (kinds.SETTLE_POLLED, kinds.VERIFICATION_COMPLETED)


def _reading(v: Any) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


class RecordedClock:
    """Serves, in log order, every recorded clock read. Exhausted or malformed, it raises ReplayDivergence (the
    first is kept in `divergence`)."""

    def __init__(self, recorded: Sequence[Event]) -> None:
        self._readings: list[float | None] = []
        for e in recorded:
            if e.kind in _CLOCK_KINDS:
                reads = e.payload.get("clock_reads", [])
                self._readings += [_reading(v) for v in reads] if isinstance(reads, list) else [None]
        self._n = 0
        self.divergence: ReplayDivergence | None = None

    def now(self) -> float:
        n = self._n
        self._n += 1
        value = self._readings[n] if n < len(self._readings) else None
        if value is None:
            got = "none left" if n >= len(self._readings) else "a malformed recorded reading"
            div = ReplayDivergence(0, "a recorded clock read", got)
            if self.divergence is None:
                self.divergence = div
            raise div
        return value

    async def sleep(self, s: float) -> None:
        return None


def _recorded_executor(recorded: Sequence[Event]) -> dict:
    started = next((e for e in recorded if e.kind == kinds.RUN_STARTED), None)
    ex: Any = started.payload if started is not None else None
    for key in ("fingerprint", "config", "port", "executor"):
        ex = ex.get(key) if isinstance(ex, dict) else None
    if not isinstance(ex, dict) or not isinstance(ex.get("id"), str) or ex.get("authority") not in ("gavel", "broker"):
        raise ReplayDivergence(0, "a recorded config.port.executor", ex)
    return copy.deepcopy(ex)


class ReplayChangeExecutor(InProcessChangeExecutor):
    def __init__(
        self, registry: ToolRegistry, recorded: Sequence[Event], *, probes_factory: Callable[..., Probes] = McpProbes,
        servers: Sequence[ServerSpec] = (), recorded_blobs: BlobStore | None = None,
    ) -> None:
        self._recorded_fp = _recorded_executor(recorded)
        super().__init__(registry, clock=RecordedClock(recorded), probes_factory=probes_factory, servers=servers)
        self.authority = self._recorded_fp["authority"]
        self._recorded = recorded
        self._recorded_blobs = recorded_blobs

    def _inheritable(self) -> list[StoredEntry]:
        """D19: the entries the live run inherited, as its ledger.opened{inherited_from} recorded them, in order."""
        out = []
        for e in self._recorded:
            p, origin = e.payload, e.payload.get("inherited_from")
            if e.kind != kinds.LEDGER_OPENED or not isinstance(origin, dict):
                continue
            if self._recorded_blobs is None or "args" not in e.blobs:
                raise ReplayDivergence(e.seq, "the recorded blobs of an inherited ledger entry", None)
            args = self._recorded_blobs.get_json(e.blobs["args"])
            out.append(StoredEntry(
                intent_key=p["intent_key"], run_id=origin["run_id"], run_dir="", step_id=None, call_id=p["call_id"],
                server=p["server"], server_fp="", tool=p["tool"], args_json=canonical(args).decode("utf-8"),
                args_hash=p["args_hash"], target=p.get("target"), state=p["state"], failure_phase=p.get("failure_phase"),
                manifest_hash=p.get("manifest_hash"), snapshot_ref=e.blobs.get("snapshot"), closed_by=None))
        return out

    def _old_blob(self, stored: StoredEntry, ref: str) -> bytes | None:
        """The inherited snapshot, from the recording's blobs."""
        return self._recorded_blobs.get(ref) if self._recorded_blobs is not None else None

    def fingerprint(self) -> dict:
        return copy.deepcopy(self._recorded_fp)

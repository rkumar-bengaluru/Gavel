"""The live service inventory (design 4.6, 7.6; M6 D13, F4, F20, P21): one logged harness read per batch.

The batch prefetches it through `inventory(kind, step_id)` before deciding any call (batch.py), and ArgValidate reads
the rows with `cached_inventory`, which never awaits, so the gates of a concurrent all-read batch write their events
in an order replay follows. The read is the executor's svc_inventory probe: a harness read through the Pipeline's
port, logged as tool.dispatched and tool.result and served from the recording in replay. A read that fails caches
no rows for its step, so `cached_inventory` raises and ArgValidate fails closed by risk (never a skipped repair).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from gavel.change.probes import Probes

InventoryKind = Literal["service"]


@dataclass(frozen=True, slots=True)
class InventoryRow:
    name: str
    display_name: str
    status: str

    def as_payload(self) -> dict[str, str]:
        return {"name": self.name, "display_name": self.display_name, "status": self.status}


class InventoryMixin:
    """`inventory` and `cached_inventory` of InProcessChangeExecutor: rows per (kind, step_id), held per run."""

    _bound: Any  # () -> (ExecutorPorts, Probes), provided by the executor

    def _inventories(self) -> dict[tuple[str, str | None], tuple[InventoryRow, ...]]:
        return self.__dict__.setdefault("_inventory_rows", {})

    async def inventory(self, kind: InventoryKind, step_id: str | None) -> tuple[InventoryRow, ...]:
        """Read the inventory now (one harness read) and cache it for `step_id`. A failure raises (ProbeError, or
        ValueError for a kind other than service) and leaves no rows for the step."""
        held = self._inventories()
        held.pop((kind, step_id), None)
        if kind != "service":
            raise ValueError(f"no inventory of kind {kind!r}")
        probes: Probes = self._bound()[1]
        rows = tuple(InventoryRow(r["name"], r["display_name"], r["status"]) for r in await probes.svc_inventory())
        held[(kind, step_id)] = rows
        return rows

    def cached_inventory(self, kind: InventoryKind, step_id: str | None) -> tuple[InventoryRow, ...]:
        """The rows the batch prefetched for `step_id`; LookupError when there are none (not prefetched, or the read
        failed): the caller fails closed."""
        try:
            return self._inventories()[(kind, step_id)]
        except KeyError:
            raise LookupError(f"no {kind} inventory was read for step {step_id!r}") from None

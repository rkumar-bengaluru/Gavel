"""The live service inventory (design 4.6, 7.6; M6 D13, F4, F20, P21): one logged harness read per batch.

The batch prefetches it through `prefetch(kind, step_id)` before deciding any call (batch.py), and ArgValidate reads
the rows with `cached_inventory`, which never awaits, so the gates of a concurrent all-read batch write their events
in an order replay follows. The read is the executor's svc_inventory probe: a harness read through the Pipeline's
port, logged as tool.dispatched and tool.result and served from the recording in replay. A read that fails caches
no rows for its step and records why, so `cached_inventory` raises a LookupError naming that cause and ArgValidate
fails closed by risk (never a skipped repair); the host_error decision's fault record names the cause (R27 I1).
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

    def _inventory_faults(self) -> dict[tuple[str, str | None], str]:
        return self.__dict__.setdefault("_inventory_fault_causes", {})

    async def prefetch(self, kind: InventoryKind, step_id: str | None) -> None:
        """The batch's read: as `inventory`, but it never raises. A failure leaves no rows for the step and records
        `"<Type>: <message>"`, which `cached_inventory`'s LookupError then carries (a refused read writes no
        tool.result, so this is the only record of why)."""
        faults = self._inventory_faults()
        faults.pop((kind, step_id), None)
        try:
            await self.inventory(kind, step_id)
        except Exception as exc:  # noqa: BLE001 - recorded, and ArgValidate fails closed on the missing rows
            faults[(kind, step_id)] = f"{type(exc).__name__}: {exc}"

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
            cause = self._inventory_faults().get((kind, step_id), "not prefetched")
            raise LookupError(f"no {kind} inventory for step {step_id!r}: {cause}") from None

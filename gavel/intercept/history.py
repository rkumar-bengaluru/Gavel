"""Read-only view of the event log handed to interceptors (design 4.3)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event, EventLog


class HistoryView:
    """Reads through to the live log; offers no way to append, sync or close it."""

    __slots__ = ("_blobs", "_log")

    def __init__(self, log: EventLog, blobs: BlobStore) -> None:
        self._log = log
        self._blobs = blobs

    def __len__(self) -> int:
        return len(self._log.events)

    def __getitem__(self, i: int) -> Event:
        return self._log.events[i]

    def __iter__(self) -> Iterator[Event]:
        return iter(list(self._log.events))

    def blob(self, sha256: str) -> bytes:
        return self._blobs.get(sha256)

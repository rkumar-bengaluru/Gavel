"""The ChangeExecutor seam (design 4.11, plan D18): preview, snapshot, dispatch, verify, rollback and receipt
for one mutating call. It reaches a server only through the ExecutorPorts the Pipeline binds."""

from gavel.change.types import ChangeExecutor, ExecutorPorts, Preview, SnapshotRef

__all__ = ["ChangeExecutor", "ExecutorPorts", "Preview", "SnapshotRef"]

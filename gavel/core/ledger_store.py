"""The persisted ledger (M4b-1 D18, D19): `<runs_dir>/ledger.sqlite`, an index of every run's ledger entries.

The Ledger upserts an entry here before it logs each open or advance, and after each reconcile, so a crash leaves
the store at least as open as the log, except an advance to expired or cancelled (nothing ran), which the store may
show before the log does. The next run inherits a crashed run's open entries from it, but only from a
dead owner (its `<run_dir>/.owner.lock` can be taken) on an identical server fingerprint. Replay never opens it.
Each call opens its own connection and closes it, so no handle outlives the call (sqlite's file lock included).
A run dir is stored relative to the store's folder when it is inside it, else absolute, and is read back with
run_dir_of: never against the current directory, so a run started elsewhere still sees a live owner as live.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gavel.core.canon import canonical
from gavel.core.owner_lock import OwnerLock

if TYPE_CHECKING:
    from gavel.core.ledger import LedgerEntry

OPEN_STATES = ("requested", "wam_pending", "dispatched", "unknown")  # gavel.core.ledger.OPEN, in a fixed order
COLUMNS = ("intent_key", "run_id", "run_dir", "step_id", "call_id", "server", "server_fp", "tool", "args_json",
           "args_hash", "target", "state", "failure_phase", "manifest_hash", "snapshot_ref", "closed_by", "machine_id")
_SCHEMA = "CREATE TABLE IF NOT EXISTS entries (intent_key TEXT PRIMARY KEY, " + ", ".join(
    f"{c} TEXT" for c in COLUMNS[1:]) + ")"
_OPEN = f"closed_by IS NULL AND state IN ({', '.join('?' for _ in OPEN_STATES)})"


@dataclass(frozen=True)
class StoredEntry:
    """One row of the store: the D18 columns, plus machine_id (final review I3)."""

    intent_key: str
    run_id: str
    run_dir: str
    step_id: str | None
    call_id: str
    server: str
    server_fp: str
    tool: str
    args_json: str
    args_hash: str
    target: str | None
    state: str
    failure_phase: str | None
    manifest_hash: str | None
    snapshot_ref: str | None
    closed_by: str | None
    machine_id: str | None = None  # the machine behind server_fp (servers.machine_id): what a revert invalidates

    @property
    def args(self) -> dict:
        args = json.loads(self.args_json)
        if not isinstance(args, dict):
            raise TypeError(f"stored args of {self.intent_key} are not an object")
        return args


class LedgerStore:
    def __init__(self, path: Path) -> None:
        """Open (or create) the store at `path` and its table."""
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(_SCHEMA)
            have = {r[1] for r in db.execute("PRAGMA table_info(entries)")}
            for c in COLUMNS[1:]:
                if c not in have:  # a store made before the column existed
                    db.execute(f"ALTER TABLE entries ADD COLUMN {c} TEXT")

    def _stored_dir(self, run_dir: str | Path) -> str:
        """`run_dir` as stored: relative to the store's folder (POSIX separators) when inside it, else absolute."""
        if not str(run_dir):
            return ""
        resolved = Path(run_dir).resolve()
        try:
            return resolved.relative_to(self.path.parent).as_posix()
        except ValueError:
            return str(resolved)

    def run_dir_of(self, entry: StoredEntry) -> Path:
        """The entry's run dir, resolved against the store's folder (never the current directory: final review I2)."""
        return self.path.parent / entry.run_dir
    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30.0)
        try:
            with db:  # one transaction: committed on success, rolled back on error
                yield db
        finally:
            db.close()

    def upsert(self, entry: LedgerEntry, *, run_id: str, run_dir: str | Path, step_id: str | None, args: dict,
               server_fp: str, manifest_hash: str | None, snapshot_ref: str | None,
               machine_id: str | None = None) -> None:
        """Insert or update the entry's row. closed_by is never touched here (only close() sets it)."""
        row: dict[str, Any] = {
            "intent_key": entry.intent_key, "run_id": run_id, "run_dir": self._stored_dir(run_dir), "step_id": step_id,
            "call_id": entry.call_id, "server": entry.server, "server_fp": server_fp, "tool": entry.tool,
            "args_json": canonical(args).decode("utf-8"), "args_hash": entry.args_hash, "target": entry.target,
            "state": entry.state, "failure_phase": entry.failure_phase, "manifest_hash": manifest_hash,
            "snapshot_ref": snapshot_ref, "machine_id": machine_id,
        }
        cols = list(row)
        sets = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
        sql = (f"INSERT INTO entries ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
               f"ON CONFLICT(intent_key) DO UPDATE SET {sets}")
        with self._db() as db:
            db.execute(sql, [row[c] for c in cols])

    def _rows(self, where: str, params: list[Any]) -> list[StoredEntry]:
        with self._db() as db:
            cur = db.execute(f"SELECT {', '.join(COLUMNS)} FROM entries WHERE {where} ORDER BY run_id, intent_key",
                             params)
            return [StoredEntry(*r) for r in cur.fetchall()]

    def open_entries(self, *, exclude_run: str, server_fps: frozenset[str]) -> list[StoredEntry]:
        """D19: the open entries a new run may inherit, `ORDER BY run_id, intent_key`: not its own, on one of
        `server_fps` exactly, and only from a dead owner (its run's owner lock can be taken)."""
        if not server_fps:
            return []
        fps = sorted(server_fps)
        where = f"{_OPEN} AND run_id != ? AND server_fp IN ({', '.join('?' for _ in fps)})"
        rows = self._rows(where, [*OPEN_STATES, exclude_run, *fps])
        return [r for r in rows if not OwnerLock.is_held(self.run_dir_of(r))]

    def all_open(self) -> list[StoredEntry]:
        """Every open entry, whatever its owner (`gavel ledger list`)."""
        return self._rows(_OPEN, list(OPEN_STATES))

    def claim(self, intent_key: str, *, from_run: str, run_id: str, run_dir: str | Path) -> bool:
        """F3: take one dead run's open entry for `run_id`, atomically (BEGIN IMMEDIATE): True only when it was
        still open and still `from_run`'s, so of two runs adopting one entry exactly one gets it."""
        db = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                cur = db.execute(f"UPDATE entries SET run_id = ?, run_dir = ? WHERE intent_key = ? AND run_id = ? "
                                 f"AND {_OPEN}",
                                 [run_id, self._stored_dir(run_dir), intent_key, from_run, *OPEN_STATES])
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return cur.rowcount == 1
        finally:
            db.close()

    def get(self, intent_key: str) -> StoredEntry | None:
        rows = self._rows("intent_key = ?", [intent_key])
        return rows[0] if rows else None

    def invalidate(self, *, machine_id: str, reason: str) -> int:
        """D19: an environment revert. Every open entry on the machine `machine_id` (whatever its server's other
        launch facts: final review I3) becomes unknown with failure_phase `reason` (the next run logs it once,
        escalates and closes it). Returns how many rows changed."""
        if not machine_id:
            raise ValueError("invalidate needs a machine id")
        with self._db() as db:
            cur = db.execute(f"UPDATE entries SET state = 'unknown', failure_phase = ? "
                             f"WHERE {_OPEN} AND machine_id = ?", [reason, *OPEN_STATES, machine_id])
            return cur.rowcount

    def close(self, intent_key: str, *, by: str) -> None:
        """Mark one open entry closed (closed_by = `by`: owner, env_reverted). KeyError when no such open entry."""
        with self._db() as db:
            cur = db.execute(f"UPDATE entries SET closed_by = ? WHERE intent_key = ? AND {_OPEN}",
                             [by, intent_key, *OPEN_STATES])
            if cur.rowcount != 1:
                raise KeyError(intent_key)

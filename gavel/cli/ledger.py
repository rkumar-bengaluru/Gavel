"""`gavel ledger list` and `gavel ledger close` (M4b-1 D19, F3): the persisted ledger, `<runs_dir>/ledger.sqlite`.

close is the owner's resolution path for an inherited `unknown` that never settles: it marks the store entry closed
(closed_by owner) and touches no machine. It refuses (exit 2) unless stdin is a TTY and the owner types the intent
key back. Everything printed comes from the store (file-supplied text), so all of it goes through escape_text.
"""

from __future__ import annotations

import sys
from pathlib import Path

from gavel.cli.escape import escape_text
from gavel.core.ledger_store import LedgerStore, StoredEntry
from gavel.core.owner_lock import OwnerLock

STORE_NAME = "ledger.sqlite"


def _line(store: LedgerStore, e: StoredEntry) -> str:
    state = f"{e.state}, {e.failure_phase}" if e.failure_phase else e.state
    owner = "live" if OwnerLock.is_held(store.run_dir_of(e)) else "dead"  # the store's rule, never the cwd (I2)
    return escape_text(f"{e.intent_key} {e.server} {e.tool} {e.target} {state} (run {e.run_id}, owner {owner}, "
                       f"call {e.call_id})")


def cmd_list(runs_dir: str) -> int:
    """Print every open entry of the store, one per line (exit 0, also when there is none or no store)."""
    path = Path(runs_dir) / STORE_NAME
    store = LedgerStore(path) if path.is_file() else None
    entries = store.all_open() if store is not None else []
    if store is None or not entries:
        print("no open ledger entries")
        return 0
    for e in entries:
        print(_line(store, e))
    return 0


def cmd_close(intent_key: str, runs_dir: str) -> int:
    """Close one open entry (closed_by owner): 0 closed; 2 refused (stdin not a TTY, no such open entry, its run
    still alive, or the key not typed back)."""
    if not sys.stdin.isatty():
        print("refused: gavel ledger close needs the owner at a terminal (stdin is not a TTY)")
        return 2
    path = Path(runs_dir) / STORE_NAME
    store = LedgerStore(path) if path.is_file() else None
    entry = store.get(intent_key) if store is not None else None
    if store is None or entry is None or entry.closed_by is not None or entry.state not in (
            "requested", "wam_pending", "dispatched", "unknown"):
        print(f"refused: no open ledger entry {escape_text(intent_key)}")
        return 2
    if OwnerLock.is_held(store.run_dir_of(entry)):  # its run is still alive and may yet reconcile it (M4)
        print(f"refused: the run that owns {escape_text(intent_key)} is still running")
        return 2
    print(_line(store, entry))
    print("Closing it records that the owner resolved it by hand; Gavel does not touch the machine.")
    try:
        typed = input("Type the intent key to close it: ")
    except EOFError:
        typed = ""
    if typed.strip() != intent_key:
        print("refused: the intent key was not typed back")
        return 2
    try:
        store.close(intent_key, by="owner")
    except KeyError:
        print(f"refused: no open ledger entry {escape_text(intent_key)}")
        return 2
    print(f"closed {escape_text(intent_key)} (closed_by owner)")
    return 0

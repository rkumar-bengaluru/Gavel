"""The persisted ledger and the owner lock (M4b-1 Task 11; D18, D19)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from gavel.core import kinds
from gavel.core.ledger import Ledger, LedgerEntry, intent_key
from gavel.core.ledger_store import COLUMNS, LedgerStore, StoredEntry
from gavel.core.owner_lock import OwnerLock, lock_is_held
from gavel.tools.servers import WINSIM_SCENARIO, server_fp, winsim_spec

FP = "f" * 64


class _Call:
    def __init__(self, call_id: str = "c1", name: str = "Spooler") -> None:
        self.id, self.server, self.name = call_id, "windows-admin-mcp", "services_stop"
        self.args = {"name": name}
        self.args_hash = "h-" + name


def _context(run_dir: Path):
    def ctx(entry: LedgerEntry) -> dict:
        return {"run_id": "RUN1", "run_dir": str(run_dir), "step_id": "step-1", "args": {"name": entry.target},
                "server_fp": FP, "manifest_hash": "m", "snapshot_ref": None}
    return ctx


def _entry(store: LedgerStore, key: str, run_id: str, run_dir: Path, state: str = "dispatched", fp: str = FP,
           machine: str | None = "winsim:m1") -> None:
    store.upsert(LedgerEntry(key, "c1", "windows-admin-mcp", "services_stop", "h", "Spooler", state), run_id=run_id,
                 run_dir=run_dir, step_id="step-1", args={"name": "Spooler"}, server_fp=fp, manifest_hash="m",
                 snapshot_ref=None, machine_id=machine)


async def test_store_is_written_before_the_log(tmp_path):
    """D18: open upserts before ledger.opened is logged, so a failing append leaves the store open; an advance is
    upserted before its ledger.advanced; a reconcile after its ledger.reconciled."""
    store = LedgerStore(tmp_path / "ledger.sqlite")
    log: list[tuple[str, dict]] = []
    fail = {"on": True}

    async def append(kind: str, payload: dict, **kw) -> None:
        if fail["on"]:
            raise OSError("disk full")
        log.append((kind, payload))

    ledger = Ledger(append, store=store, context=_context(tmp_path / "RUN1"))
    key = intent_key("RUN1", "services_stop", {"name": "Spooler"}, None)
    with pytest.raises(OSError):
        await ledger.open(key, _Call())
    assert log == [] and len(ledger) == 0
    (row,) = store.open_entries(exclude_run="OTHER", server_fps=frozenset({FP}))
    assert (row.intent_key, row.state, row.run_id, row.closed_by) == (key, "requested", "RUN1", None)

    fail["on"] = False
    await ledger.open(key, _Call())
    fail["on"] = True
    with pytest.raises(OSError):
        await ledger.advance(key, "wam_pending")
    assert store.get(key).state == "wam_pending" and ledger.entry(key).state == "requested"  # the store is ahead
    fail["on"] = False
    await ledger.advance(key, "wam_pending")
    await ledger.advance(key, "dispatched")
    fail["on"] = True
    with pytest.raises(OSError):
        await ledger.close(key, "verified", late=True)
    assert store.get(key).state == "dispatched"  # a reconcile is persisted only after it is logged
    fail["on"] = False
    await ledger.close(key, "verified", late=True)
    assert store.get(key).state == "verified" and store.open_entries(exclude_run="X", server_fps=frozenset({FP})) == []
    assert [k for k, _ in log] == [kinds.LEDGER_OPENED, kinds.LEDGER_ADVANCED, kinds.LEDGER_ADVANCED,
                                   kinds.LEDGER_RECONCILED]


def test_store_needs_a_context(tmp_path):
    async def append(kind: str, payload: dict) -> None: ...

    with pytest.raises(ValueError, match="context"):
        Ledger(append, store=LedgerStore(tmp_path / "l.sqlite"))


def test_stored_entry_has_the_d18_columns_and_is_frozen(tmp_path):
    assert COLUMNS == ("intent_key", "run_id", "run_dir", "step_id", "call_id", "server", "server_fp", "tool",
                       "args_json", "args_hash", "target", "state", "failure_phase", "manifest_hash", "snapshot_ref",
                       "closed_by", "machine_id")
    store = LedgerStore(tmp_path / "ledger.sqlite")
    _entry(store, "k1", "RUN1", tmp_path / "RUN1")
    row = store.get("k1")
    assert isinstance(row, StoredEntry) and row.args == {"name": "Spooler"}
    with pytest.raises(AttributeError):
        row.state = "verified"  # type: ignore[misc]


def test_open_entries_order_scope_and_owner(tmp_path):
    """ORDER BY run_id, intent_key; never the asking run's own; only the given fingerprints; only dead owners."""
    store = LedgerStore(tmp_path / "ledger.sqlite")
    _entry(store, "kb", "RUN2", tmp_path / "RUN2")
    _entry(store, "kz", "RUN1", tmp_path / "RUN1")
    _entry(store, "ka", "RUN2", tmp_path / "RUN2")
    _entry(store, "kother", "RUN1", tmp_path / "RUN1", fp="0" * 64)
    _entry(store, "kmine", "RUN3", tmp_path / "RUN3")
    _entry(store, "kdone", "RUN1", tmp_path / "RUN1", state="verified")
    got = store.open_entries(exclude_run="RUN3", server_fps=frozenset({FP}))
    assert [(r.run_id, r.intent_key) for r in got] == [("RUN1", "kz"), ("RUN2", "ka"), ("RUN2", "kb")]
    assert store.open_entries(exclude_run="RUN3", server_fps=frozenset()) == []
    with OwnerLock(tmp_path / "RUN2"):  # RUN2 is alive: its entries are not inheritable
        assert [r.intent_key for r in store.open_entries(exclude_run="RUN3", server_fps=frozenset({FP}))] == ["kz"]


def test_invalidate_and_close(tmp_path):
    store = LedgerStore(tmp_path / "ledger.sqlite")
    _entry(store, "k1", "RUN1", tmp_path / "RUN1")
    _entry(store, "k2", "RUN1", tmp_path / "RUN1", state="wam_pending")
    _entry(store, "k3", "RUN1", tmp_path / "RUN1", machine="winsim:other")
    _entry(store, "k4", "RUN1", tmp_path / "RUN1", machine=None)
    with pytest.raises(ValueError):
        store.invalidate(machine_id="", reason="env_reverted")  # no machine: never "every entry without one"
    assert store.invalidate(machine_id="winsim:m1", reason="env_reverted") == 2
    assert {(r.intent_key, r.state, r.failure_phase) for r in store.all_open()} == {
        ("k1", "unknown", "env_reverted"), ("k2", "unknown", "env_reverted"), ("k3", "dispatched", None),
        ("k4", "dispatched", None)}
    store.close("k1", by="owner")
    assert store.get("k1").closed_by == "owner" and "k1" not in {r.intent_key for r in store.all_open()}
    with pytest.raises(KeyError):
        store.close("k1", by="owner")  # no longer open
    with pytest.raises(KeyError):
        store.close("nope", by="owner")
    _entry(store, "k1", "RUN1", tmp_path / "RUN1")  # a later upsert never reopens a closed entry
    assert store.get("k1").closed_by == "owner"


def test_owner_lock(tmp_path):
    run = tmp_path / "RUN1"
    assert not OwnerLock.is_held(run)  # never taken
    lock = OwnerLock(run).acquire()
    try:
        assert OwnerLock.is_held(run)
        with pytest.raises(OSError):
            OwnerLock(run).acquire()
        held: list[bool] = []
        t = threading.Thread(target=lambda: held.append(OwnerLock.is_held(run)))
        t.start()
        t.join()
        assert held == [True]
    finally:
        lock.release()
    assert not OwnerLock.is_held(run) and not lock_is_held(tmp_path / "missing.lock")
    with OwnerLock(run):
        assert OwnerLock.is_held(run)


def test_server_fp_is_the_spec_fingerprint_hash(tmp_path):
    a = winsim_spec(WINSIM_SCENARIO, 7, state_file=tmp_path / "x.json")
    assert server_fp(a) == server_fp(winsim_spec(WINSIM_SCENARIO, 7, state_file=tmp_path / "x.json"))
    assert server_fp(a) != server_fp(winsim_spec(WINSIM_SCENARIO, 7, state_file=tmp_path / "y.json"))
    assert server_fp(a) != server_fp(winsim_spec(WINSIM_SCENARIO, 7))
    assert len(server_fp(a)) == 64


def test_claim_is_atomic_and_single(tmp_path):
    """F3 (fix round 1): claim moves a dead run's open entry to the claiming run only while it is still that dead
    run's and still open; a second claimer, or a claim of a closed entry, gets False."""
    store = LedgerStore(tmp_path / "ledger.sqlite")
    _entry(store, "k1", "RUN0", tmp_path / "RUN0")
    other = LedgerStore(tmp_path / "ledger.sqlite")  # another run's handle on the same file
    assert store.claim("k1", from_run="RUN0", run_id="RUNA", run_dir=tmp_path / "RUNA") is True
    assert other.claim("k1", from_run="RUN0", run_id="RUNB", run_dir=tmp_path / "RUNB") is False
    row = store.get("k1")
    assert (row.run_id, row.run_dir, row.state) == ("RUNA", "RUNA", "dispatched")  # relative to the store's folder
    assert store.run_dir_of(row) == (tmp_path / "RUNA").resolve()
    store.close("k1", by="owner")
    assert store.claim("k1", from_run="RUNA", run_id="RUNC", run_dir=tmp_path / "RUNC") is False
    assert store.claim("nope", from_run="RUN0", run_id="RUNA", run_dir=tmp_path) is False


def test_owner_lock_held_here(tmp_path):
    run = tmp_path / "RUN1"
    assert not OwnerLock.held_here(run)
    with OwnerLock(run):
        assert OwnerLock.held_here(run) and OwnerLock.is_held(run)
        assert OwnerLock.is_held(run)  # a probe releases only its own try, never the holder's lock
    assert not OwnerLock.held_here(run) and not OwnerLock.is_held(run)


def test_run_dir_is_kept_relative_to_the_store_not_the_cwd(tmp_path, monkeypatch):
    """Final review I2: a run dir given relative to the cwd is stored relative to the store's folder (one outside it
    absolute) and read back against the store's folder, so a live owner is still live seen from another cwd."""
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    store = LedgerStore(Path("runs") / "ledger.sqlite")
    _entry(store, "k1", "RUN0", Path("runs") / "RUN0")
    _entry(store, "k2", "RUNX", tmp_path / "outside" / "RUNX")
    assert store.get("k1").run_dir == "RUN0"
    assert store.get("k2").run_dir == str((tmp_path / "outside" / "RUNX").resolve())
    with OwnerLock(Path("runs") / "RUN0"):
        monkeypatch.chdir(tmp_path / "elsewhere")
        assert store.run_dir_of(store.get("k1")) == (tmp_path / "runs" / "RUN0").resolve()
        again = LedgerStore(tmp_path / "runs" / "ledger.sqlite")
        assert [r.intent_key for r in again.open_entries(exclude_run="RUN9", server_fps=frozenset({FP}))] == ["k2"]
        monkeypatch.chdir(tmp_path)


def test_owner_lock_release_discards_the_key_it_took(tmp_path, monkeypatch):
    """Final review I2b: the key held_here knows a lock by is resolved once, at acquire, so a release after a chdir
    still discards it (a relative run dir no longer resolves to the same path)."""
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    lock = OwnerLock(Path("RUN1")).acquire()
    monkeypatch.chdir(tmp_path / "elsewhere")
    lock.release()
    assert not OwnerLock.held_here(tmp_path / "RUN1")

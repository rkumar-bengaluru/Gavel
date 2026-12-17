"""`gavel ledger list|close` and `gavel run`'s owner lock and store (M4b-1 Task 11; D18, D19, F3).

close prompts the owner: every test monkeypatches stdin's isatty and input, so nothing waits on a real terminal.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from gavel.cli import ledger as cli_ledger
from gavel.cli.main import main
from gavel.core.ledger import LedgerEntry
from gavel.core.ledger_store import LedgerStore
from gavel.core.owner_lock import OwnerLock

BIDI = "Spooler\u202egnp.exe"  # a right-to-left override in a store-supplied target


def _store(tmp_path: Path) -> tuple[LedgerStore, str]:
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = "k" * 64
    store.upsert(LedgerEntry(key, "c1", "windows-admin-mcp", "services_stop", "h", BIDI, "unknown"),
                 run_id="RUN1", run_dir=tmp_path / "RUN1", step_id="step-1", args={"name": BIDI}, server_fp="f",
                 manifest_hash="m", snapshot_ref=None)
    return store, key


class _Stdin(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__("")
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _close(monkeypatch, tmp_path: Path, key: str, *, tty: bool, typed: str | None = None) -> int:
    monkeypatch.setattr("sys.stdin", _Stdin(tty))
    asked: list[str] = []

    def fake_input(prompt: str = "") -> str:
        asked.append(prompt)
        if typed is None:
            raise AssertionError("prompted without a TTY")
        return typed

    monkeypatch.setattr("builtins.input", fake_input)
    code = main(["ledger", "close", key, "--runs-dir", str(tmp_path)])
    if not tty:
        assert asked == []  # never prompted without a terminal
    return code


def test_ledger_close_owner_only(tmp_path, monkeypatch, capsys):
    """F3: stdin not a TTY -> exit 2 (never prompted); TTY + a wrong key typed -> exit 2; TTY + the key typed back
    -> closed_by owner. Store-supplied text is escaped."""
    store, key = _store(tmp_path)
    assert _close(monkeypatch, tmp_path, key, tty=False) == 2
    assert "not a TTY" in capsys.readouterr().out and store.get(key).closed_by is None
    assert _close(monkeypatch, tmp_path, key, tty=True, typed="k" * 63) == 2
    out = capsys.readouterr().out
    assert "not typed back" in out and store.get(key).closed_by is None
    assert "\u202e" not in out and "\\u202e" in out  # escape_text on the entry line
    assert _close(monkeypatch, tmp_path, key, tty=True, typed=key + "\n") == 0
    assert store.get(key).closed_by == "owner" and f"closed {key}" in capsys.readouterr().out
    assert _close(monkeypatch, tmp_path, key, tty=True, typed=key) == 2  # no longer open
    assert "no open ledger entry" in capsys.readouterr().out


def test_ledger_close_refuses_while_the_owner_runs(tmp_path, monkeypatch, capsys):
    """Final review M4: an entry whose run still holds its owner lock is refused (exit 2) before any prompt: the
    live run may yet reconcile it."""
    store, key = _store(tmp_path)
    monkeypatch.setattr("sys.stdin", _Stdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("prompted while the owner is live"))
    with OwnerLock(tmp_path / "RUN1"):
        assert main(["ledger", "close", key, "--runs-dir", str(tmp_path)]) == 2
    assert "still running" in capsys.readouterr().out and store.get(key).closed_by is None


def test_ledger_list_owner_liveness_from_another_cwd(tmp_path, monkeypatch, capsys):
    """Final review I2: `gavel ledger list` resolves a run dir against the store's folder, not the cwd."""
    (tmp_path / "runs").mkdir()
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    store = LedgerStore(Path("runs") / "ledger.sqlite")
    store.upsert(LedgerEntry("k" * 64, "c1", "windows-admin-mcp", "services_stop", "h", "Spooler", "unknown"),
                 run_id="RUN1", run_dir=Path("runs") / "RUN1", step_id="step-1", args={"name": "Spooler"},
                 server_fp="f", manifest_hash="m", snapshot_ref=None)
    with OwnerLock(Path("runs") / "RUN1"):
        monkeypatch.chdir(tmp_path / "elsewhere")
        assert cli_ledger.cmd_list(str(tmp_path / "runs")) == 0
        assert "owner live" in capsys.readouterr().out
        monkeypatch.chdir(tmp_path)


def test_ledger_close_unknown_key_and_no_store(tmp_path, monkeypatch, capsys):
    assert _close(monkeypatch, tmp_path, "nope", tty=True, typed="nope") == 2  # no store at all
    assert not (tmp_path / "ledger.sqlite").exists()
    _store(tmp_path)
    monkeypatch.setattr("sys.stdin", _Stdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("prompted for a key with no open entry"))
    assert main(["ledger", "close", "nope\x1b[2J", "--runs-dir", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "no open ledger entry" in out and "\x1b" not in out


def test_ledger_list(tmp_path, capsys):
    assert main(["ledger", "list", "--runs-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "no open ledger entries"
    assert not (tmp_path / "ledger.sqlite").exists()  # list creates no store
    _, key = _store(tmp_path)
    with OwnerLock(tmp_path / "RUN1"):
        assert main(["ledger", "list", "--runs-dir", str(tmp_path)]) == 0
        out = capsys.readouterr().out
    assert key in out and "unknown" in out and "owner live" in out and "\u202e" not in out
    assert cli_ledger.cmd_list(str(tmp_path)) == 0 and "owner dead" in capsys.readouterr().out


def test_gavel_run_holds_the_owner_lock_and_opens_the_store(tmp_path, monkeypatch, capsys):
    """D18, D19: `gavel run` takes <run_dir>/.owner.lock first and holds it for the run's life, and builds its
    executor with the store at <runs-dir>/ledger.sqlite."""
    from conftest import FakeAdapter, make_response

    from gavel.change.executor import InProcessChangeExecutor
    from gavel.models.profiles import load_profile

    seen: list = []

    class Adapter(FakeAdapter):
        async def complete(self, req):
            (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
            seen.append(OwnerLock.is_held(run_dir))
            return await super().complete(req)

    stores: list = []
    real_init = InProcessChangeExecutor.__init__

    def init(self, *a, **kw):
        stores.append(kw.get("store"))
        real_init(self, *a, **kw)

    monkeypatch.setattr(InProcessChangeExecutor, "__init__", init)
    adapter = Adapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "--impl", "winsim", "x"]) == 0
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert seen == [True] and not OwnerLock.is_held(run_dir) and (run_dir / ".owner.lock").is_file()
    (store,) = stores
    assert isinstance(store, LedgerStore) and store.path == (tmp_path / "ledger.sqlite").resolve()
    assert store.path.is_file()
    capsys.readouterr()

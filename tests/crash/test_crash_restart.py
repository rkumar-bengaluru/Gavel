"""The killed-process harness (M4b-1 Task 11; D17, D19, F3, F13).

A child process (tests/fakes/crash_child.py) runs services_stop Spooler on WinSim with a state file and freezes at a
chosen point; this test kills it with `proc.kill()` on its own Popen handle, never by a PID. WinSim, the grandchild,
then exits on stdin EOF (the MCP SDK's job object also reaps it): its state-file lock becoming free within 10 s shows
it is gone (F13). A second, in-process run on the same runs dir and state file inherits what the child left. Only
WinSim runs here: never real windows-admin-mcp, and nothing touches this machine's services.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from fakes.crash_child import PROFILE_NAME, crash_spec

from gavel.change.executor import InProcessChangeExecutor
from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.core.ledger_store import LedgerStore
from gavel.core.loop import run
from gavel.core.owner_lock import OwnerLock, lock_is_held
from gavel.core.ulid import new_ulid
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile
from gavel.tools import local_registry

HERE = Path(__file__).resolve().parent
CHILD = HERE.parents[0] / "fakes" / "crash_child.py"
START_S = 300.0  # the child's start on a slow machine: imports, WinSim's launch, the startup reads
GONE_S = 10.0  # F13: WinSim is gone within 10 s of the kill


def _events(run_dir: Path) -> list:
    path = run_dir / "events.jsonl"
    if not path.is_file():
        return []
    events, _ = read_events(path)  # a line being written is not read yet
    return events


def _child_run(runs: Path) -> Path | None:
    dirs = [p for p in runs.iterdir() if p.is_dir()]
    return dirs[0] if dirs else None


def _wait(cond, timeout: float, what: str, proc: subprocess.Popen) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        if proc.poll() is not None:
            raise AssertionError(f"the child exited ({proc.returncode}) before {what}")
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def _crash(tmp_path: Path, hang: str, until) -> tuple[Path, Path, str]:
    """Run the child until `until(events)` holds and it has frozen, then kill it by its handle. Returns (runs dir,
    state file, the child's run id)."""
    runs, state_file, hung = tmp_path / "runs", tmp_path / "state.json", tmp_path / "hung"
    runs.mkdir()
    proc = subprocess.Popen(
        [sys.executable, str(CHILD), "--runs-dir", str(runs), "--state-file", str(state_file), "--hang", hang,
         "--hung", str(hung)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        _wait(lambda: hung.is_file() and (d := _child_run(runs)) is not None and until(_events(d)), START_S,
              f"the child to freeze ({hang})", proc)
        run_dir = _child_run(runs)
        assert run_dir is not None and OwnerLock.is_held(run_dir)  # the child is alive and owns its run
        assert lock_is_held(state_file.with_name(state_file.name + ".lock"))  # and so is its WinSim
    finally:
        proc.kill()  # the handle we own: never a PID
        out = proc.communicate(timeout=60)[0]
    lock = state_file.with_name(state_file.name + ".lock")
    end = time.monotonic() + GONE_S
    while lock_is_held(lock) and time.monotonic() < end:
        time.sleep(0.1)
    assert not lock_is_held(lock), f"WinSim still holds its state file {GONE_S} s after the kill: {out!r}"
    assert not OwnerLock.is_held(run_dir)  # the dead child's owner lock is free: its entries are inheritable
    return runs, state_file, run_dir.name


def _second_run(runs: Path, state_file: Path) -> tuple[Path, list, str]:
    """An in-process run on the same runs dir and state file, built as replay rebuilds it (no toy, no artifacts):
    the model only says done. Returns (its run dir, its events, its status)."""
    spec = crash_spec(state_file)
    registry = local_registry([spec])
    registry.set_definitions("toy", [], impl="local")
    run_id = new_ulid()
    run_dir = runs / run_id
    profile = load_profile(PROFILE_NAME)
    budgets, state = Budgets(tokens=10**9), BudgetState()
    with OwnerLock(run_dir):
        log = EventLog.create(run_dir, run_id)
        executor = InProcessChangeExecutor(registry, servers=[spec], store=LedgerStore(runs / "ledger.sqlite"))
        pipeline = Pipeline(
            required_interceptors(registry, budgets, state, executor), log,
            Principal(user="user:second", host=socket.gethostname(), session_id=run_id, elevation="standard"),
            ScriptedApprovalPort([]), registry=registry, servers=[spec], executor=executor,
            adapter=FakeAdapter(profile, [make_response("done")]),
        )
        result = asyncio.run(run("check the spooler", profile=profile, port=pipeline, log=log, principal="user:second",
                                 budgets=budgets, budget_state=state,
                                 extra_fingerprint={"profile_name": PROFILE_NAME, "toy": False}))
        log.close()
    return run_dir, log.events, result.status


def _confirm_sent(events: list) -> bool:
    return any(e.kind == kinds.TOOL_DISPATCHED and e.payload.get("purpose") == "confirm_flow"
               and e.payload.get("tool") == "confirm_action" for e in events)


def test_crash_restart(tmp_path, capsys):
    runs, state_file, first_run_id = _crash(tmp_path, "after-commit", _confirm_sent)
    status = {r["name"]: r["status"] for r in json.loads(state_file.read_text(encoding="utf-8"))["services"]}
    assert status["Spooler"] == "Stopped"  # committed before the child froze
    store = LedgerStore(runs / "ledger.sqlite")
    (left,) = store.all_open()
    assert (left.run_id, left.state) == (first_run_id, "dispatched")
    second, events, result = _second_run(runs, state_file)
    opened = next(e.payload for e in events if e.kind == kinds.LEDGER_OPENED)
    reconciled = next(e.payload for e in events if e.kind == kinds.LEDGER_RECONCILED)
    assert opened["inherited_from"]["run_id"] == first_run_id and opened["state"] == "dispatched"
    assert opened["inherited_from"]["intent_key"] == left.intent_key == reconciled["intent_key"]
    assert reconciled["outcome"] == "verified" and reconciled["late"] is True
    assert result == "completed" and store.all_open() == [] and store.get(left.intent_key).run_id == second.name
    snapshot = next(e for e in events if e.kind == kinds.LEDGER_OPENED).blobs.get("snapshot")
    assert snapshot is not None and (second / "blobs").exists()  # the child's snapshot, copied into this run
    capsys.readouterr()
    assert main(["replay", "--exact", str(second)]) == 0  # inheritance served from the recording
    assert capsys.readouterr().out.startswith("fidelity: equal")


def test_crash_while_pending_expires(tmp_path):
    """Killed at wam_pending (the store and the log say so; confirm_action never sent): the next run inherits the
    entry and expires it. Spooler still runs."""
    def pending(events: list) -> bool:
        return any(e.kind == kinds.LEDGER_ADVANCED and e.payload.get("to") == "wam_pending" for e in events)

    runs, state_file, first_run_id = _crash(tmp_path, "pending", pending)
    store = LedgerStore(runs / "ledger.sqlite")
    (left,) = store.all_open()
    assert (left.run_id, left.state) == (first_run_id, "wam_pending")
    _, events, _ = _second_run(runs, state_file)
    opened = next(e.payload for e in events if e.kind == kinds.LEDGER_OPENED)
    assert opened["inherited_from"] == {"run_id": first_run_id, "intent_key": left.intent_key}
    assert opened["state"] == "wam_pending"
    (expired,) = [e.payload for e in events if e.kind == kinds.LEDGER_ADVANCED]
    assert (expired["from"], expired["to"]) == ("wam_pending", "expired")
    assert store.get(left.intent_key).state == "expired" and store.all_open() == []
    status = {r["name"]: r["status"] for r in json.loads(state_file.read_text(encoding="utf-8"))["services"]}
    assert status["Spooler"] == "Running"


def test_crash_harness_never_kills_by_pid():
    """F13, static: the harness kills only its own Popen child by handle. No kill command or kill call by process
    id, no signal sent by process id and no process-table lookup in tests/crash/ or the child fake (the patterns are
    split so this file does not match itself)."""
    banned = ["task" + "kill", r"os\." + "kill", "kill" + "pg", "ps" + "util", "Stop-" + "Process",
              r"\." + "pid" + r"\b", r"signal\." + "SIG", "send_" + "signal", "_" + "descendants", "_" + "parents"]
    files = sorted(HERE.rglob("*.py")) + [CHILD]
    assert len(files) >= 2
    for f in files:
        text = f.read_text(encoding="utf-8")
        for pat in banned:
            assert re.search(pat, text) is None, f"{f.name}: {pat}"
    assert "proc.kill()" in (HERE / "test_crash_restart.py").read_text(encoding="utf-8")

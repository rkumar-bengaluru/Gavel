"""The crash test's child run (M4b-1 Task 11; D19, F13): test fake, launched as a Python script by tests/crash/.

    python crash_child.py --runs-dir DIR --state-file PATH --hang after-commit|pending --hung PATH

One live Gavel run, as `gavel run` makes it (its owner lock first, the store at <runs-dir>/ledger.sqlite), over
WinSim (`python -m gavel.bench.winsim --state-file PATH`, impl winsim: the fingerprint the parent's second run uses)
with every card approved and a scripted model that calls services_stop Spooler. It then freezes, and the parent kills
it by its Popen handle:

- `after-commit`: confirm_action's reply has arrived (WinSim ran it and saved its state file), and the process
  blocks before it logs anything more: the entry is `dispatched`, the change committed. The hang is in this process,
  not in WinSim, so WinSim stays responsive and exits on stdin EOF once its parent is gone;
- `pending`: the process blocks as the entry is about to be upserted `dispatched` (D18: the store is written before
  the log), before confirm_action is sent: the store and the log say `wam_pending`, and nothing ran.

Before it blocks it writes the `--hung` file. It touches no real machine: WinSim, over the packaged scenario.
"""

from __future__ import annotations

import argparse
import asyncio
import socket
import sys
import time
from pathlib import Path
from typing import Any

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.ledger_store import LedgerStore
from gavel.core.loop import run
from gavel.core.owner_lock import OwnerLock
from gavel.core.ulid import new_ulid
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.mcp import dispatch
from gavel.models.base import ModelResponse, ToolCallReq, Usage
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, winsim_spec

PROFILE_NAME = "test-frontier"
STOP_ARGS = {"name": "Spooler", "force": True}


def crash_spec(state_file: Path) -> ServerSpec:
    """The WinSim both runs use: the same launch facts, so the same server fingerprint (D18)."""
    return winsim_spec(WINSIM_SCENARIO, 7, time_scale=0, state_file=state_file, call_timeout_s=60.0)


def _response(text: str = "", calls: tuple[ToolCallReq, ...] = ()) -> ModelResponse:
    return ModelResponse(text=text, tool_calls=calls, usage=Usage(input=10, output=5), latency_ms=1,
                         provider_request_id=None, stop_reason="tool_use" if calls else "end_turn", model="fake",
                         provider_blocks=None, raw={})


class ScriptedAdapter:
    def __init__(self, profile: Any, script: list[ModelResponse]) -> None:
        self.profile, self.script = profile, list(script)

    def build_payload(self, req: Any) -> dict:
        return {"fake": True}

    async def complete(self, req: Any) -> ModelResponse:
        return self.script.pop(0)


class Approve:
    async def request(self, card: Any) -> ApprovalDecision:
        return ApprovalDecision("approve", "human:crash-test")


def _freeze(hung: Path) -> None:
    hung.write_text("hung", encoding="utf-8")
    while True:  # blocks the event loop: nothing more is logged or sent
        time.sleep(3600)


def _arm(mode: str, hung: Path) -> None:
    if mode == "after-commit":
        call = dispatch.McpTransport.call

        async def confirmed_then_freeze(self: Any, server: str, name: str, args: dict, **kw: Any) -> Any:
            result = await call(self, server, name, args, **kw)
            if name == "confirm_action":
                _freeze(hung)
            return result

        dispatch.McpTransport.call = confirmed_then_freeze  # type: ignore[method-assign]
    else:
        upsert = LedgerStore.upsert

        def freeze_before_dispatched(self: Any, entry: Any, **kw: Any) -> None:
            if entry.state == "dispatched":
                _freeze(hung)
            upsert(self, entry, **kw)

        LedgerStore.upsert = freeze_before_dispatched  # type: ignore[method-assign]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="crash_child.py")
    p.add_argument("--runs-dir", type=Path, required=True)
    p.add_argument("--state-file", type=Path, required=True)
    p.add_argument("--hang", choices=("after-commit", "pending"), required=True)
    p.add_argument("--hung", type=Path, required=True)
    a = p.parse_args(argv)
    _arm(a.hang, a.hung)
    run_id = new_ulid()
    run_dir = a.runs_dir / run_id
    with OwnerLock(run_dir):  # D19: first, as `gavel run` takes it
        spec = crash_spec(a.state_file)
        registry = local_registry([spec])
        registry.set_definitions("toy", [], impl="local")
        log = EventLog.create(run_dir, run_id)
        profile = load_profile(PROFILE_NAME)
        budgets, state = Budgets(tokens=10**9), BudgetState()
        executor = InProcessChangeExecutor(registry, servers=[spec], store=LedgerStore(a.runs_dir / "ledger.sqlite"))
        pipeline = Pipeline(
            required_interceptors(registry, budgets, state, executor), log,
            Principal(user="user:crash", host=socket.gethostname(), session_id=run_id, elevation="standard"),
            Approve(), registry=registry, servers=[spec], executor=executor,  # type: ignore[arg-type]
            adapter=ScriptedAdapter(profile, [_response(calls=(ToolCallReq(id="c1", name="services_stop",
                                                                           args=dict(STOP_ARGS)),)),
                                              _response("done")]),
        )
        asyncio.run(run("stop the spooler", profile=profile, port=pipeline, log=log, principal="user:crash",
                        budgets=budgets, budget_state=state,
                        extra_fingerprint={"profile_name": PROFILE_NAME, "toy": False}))
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

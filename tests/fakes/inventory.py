"""A Pipeline over an in-process WinSim for the live-inventory tests (M6 Task 14, D13): test fake, generic services.

The scenario is written to the test's tmp_path: Spooler (display name "Print Spooler"), Fax, EventLog (on the shipped
critical_services list), W32Time, Dhcp and Dnscache, none depending on another, so a stop needs no force. `calls`
records every tools/call WinSim answers (harness reads included), so a replay can show it made none. `live` runs a
scripted model through the loop; `replay` runs the recording through a replay Pipeline (RecordedAdapter,
RecordedTransport, ReplayChangeExecutor) and returns compare_events' report.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from conftest import FakeAdapter, ScriptedApprovalPort

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayApprovalPort, compare_events
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools import local_registry
from gavel.tools.servers import ServerSpec

WAM = "windows-admin-mcp"
INVENTORY = "sim_probe_svc_inventory"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
PROFILE = load_profile("test-frontier")
SCENARIO = """services:
  - {name: Spooler, display_name: Print Spooler, status: Running, start_mode: Automatic}
  - {name: Fax, display_name: Fax, status: Running, start_mode: Manual}
  - {name: EventLog, display_name: Windows Event Log, status: Running, start_mode: Automatic}
  - {name: W32Time, display_name: Windows Time, status: Running, start_mode: Manual}
  - {name: Dhcp, display_name: DHCP Client, status: Running, start_mode: Automatic}
  - {name: Dnscache, display_name: DNS Client, status: Running, start_mode: Automatic}
"""


class InventoryRig:
    def __init__(self, tmp_path: Path, *, decisions: Sequence[Any] = (), script: Sequence[Any] = (),
                 scenario: str = SCENARIO, edit: Callable[[list], list] | None = None, run_mode: str = "live") -> None:
        self.clock = ManualClock()
        tmp_path.mkdir(parents=True, exist_ok=True)
        path = tmp_path / "scenario.yaml"
        path.write_text(scenario, encoding="utf-8")
        self.scenario = load_scenario(path, clock=self.clock, seed=7)
        self.calls: list[tuple[str, dict]] = []
        server = build_server(self.scenario, on_call=lambda name, args: self.calls.append((name, args)))
        self.spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                               call_timeout_s=5, inproc=server)
        self.registry = local_registry([self.spec])
        self.log = EventLog.create(tmp_path / "run")
        self.budgets, self.state = Budgets(tokens=10**9), BudgetState()
        self.executor = InProcessChangeExecutor(self.registry, clock=self.clock)
        self.port = ScriptedApprovalPort(list(decisions))
        self.items = required_interceptors(self.registry, self.budgets, self.state, self.executor)
        if edit is not None:
            self.items = edit(self.items)
        self.adapter = FakeAdapter(PROFILE, list(script))
        self.pipeline = Pipeline(self.items, self.log, PRINCIPAL, self.port, run_mode, registry=self.registry,
                                 servers=[self.spec], executor=self.executor, adapter=self.adapter)

    async def start(self) -> None:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": self.pipeline.fingerprint()}}})
        await self.pipeline.agent_startup()

    async def batch(self, *reqs: tuple[str, dict], step: str = "step-1") -> list:
        calls = [ToolCallReq(id=f"c{n + 1}", name=name, args=dict(args)) for n, (name, args) in enumerate(reqs)]
        return await self.pipeline.tool_batch(calls, step_id=step)

    async def live(self, task: str) -> Any:
        result = await run(task, profile=PROFILE, port=self.pipeline, log=self.log, principal="tester",
                           budgets=self.budgets, budget_state=self.state)
        self.log.close()
        return result

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def decisions(self, interceptor: str) -> list[dict]:
        return [e.payload for e in self.events(kinds.DECISION_MADE) if e.payload["interceptor"] == interceptor]

    def dispatched(self, purpose: str) -> list:
        return [e for e in self.events(kinds.TOOL_DISPATCHED) if e.payload["purpose"] == purpose]

    def inventory_reads(self) -> list:
        return [e for e in self.dispatched("harness_read") if e.payload["tool"] == INVENTORY]


async def replay(tmp_path: Path, live: InventoryRig, task: str) -> tuple[Any, InventoryRig]:
    """The recording through a replay Pipeline over a fresh WinSim (whose `calls` must stay empty)."""
    shadow = InventoryRig(tmp_path / "shadow")  # only its server and its call list are used
    recorded = live.log.events
    registry = local_registry([shadow.spec])
    executor = ReplayChangeExecutor(registry, recorded)
    approvals = ReplayApprovalPort(recorded)
    mint, check = recorded_token_clocks(recorded)
    log = EventLog.create(tmp_path / "replay")
    budgets, state = Budgets(tokens=10**9), BudgetState()
    p = Pipeline(
        required_interceptors(registry, budgets, state, executor), log, PRINCIPAL, approvals, "replay", clock=mint,
        dispatch_clock=check, registry=registry, servers=[shadow.spec], recorded=recorded,
        recorded_blobs=live.log.blobs, origin_run_id=live.log.run_id, executor=executor, id_source=approvals.next_id,
        adapter=RecordedAdapter(recorded, live.log.blobs, PROFILE),
    )
    await run(task, profile=PROFILE, port=p, log=log, principal="tester", budgets=budgets, budget_state=state,
              mode="replay")
    log.close()
    assert p.replay_divergence is None, p.replay_divergence
    return compare_events(recorded, log.events), shadow

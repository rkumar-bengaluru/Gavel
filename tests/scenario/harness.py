"""The spooler maintenance scenario (Task 15b, D12): a scripted model and a scripted human over WinSim.

run_scenario builds the Pipeline as `gavel run` (cmd_run) does in bench mode: the required bundle, one
InProcessChangeExecutor per run, the toy server off, the artifact tools on, the same run.started fingerprint extras. In process (the
default), WinSim is build_server over one ManualClock, which the executor shares as its SettleClock, so settle
costs no real time; the only real waits are the client's transport timeouts (call_timeout_s, 0.5 s).
"""

from __future__ import annotations

import asyncio
import dataclasses
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.approval.port import ApprovalDecision
from gavel.bench.task_load import load_task
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.ulid import new_ulid
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Mode, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.servers import winsim_spec

TASK = load_task("spooler_maintenance")
PROFILE_NAME = "test-frontier"
PROFILE = load_profile(PROFILE_NAME)
PRINCIPAL = "user:scenario"
FAULTS = ("clean", "silent_drop", "delayed", "crash_after_start", "lost_ack", "late_commit")

# The fake model's steps: each a turn of tool calls, then the answer.
SCRIPT: list[list[tuple[str, dict]] | str] = [
    [("services_get", {"name": "Spooler"})],
    [("services_stop", {"name": "Spooler", "force": True})],
    [("services_list", {"status": "Stopped"})],
    [("services_start", {"name": "Spooler"}), ("services_start", {"name": "Fax"}),
     ("services_start", {"name": "PrintNotify"})],
    "done",
]


def fake_model(steps: list[list[tuple[str, dict]] | str] | None = None) -> Any:
    """A FakeAdapter serving `steps` (default SCRIPT)."""
    script, n = [], 0
    for step in SCRIPT if steps is None else steps:
        if isinstance(step, str):
            script.append(make_response(text=step))
            continue
        calls = []
        for name, args in step:
            n += 1
            calls.append(ToolCallReq(id=f"t{n}", name=name, args=dict(args)))
        script.append(make_response(tool_calls=calls))
    return FakeAdapter(PROFILE, script)


class HumanPort(ScriptedApprovalPort):
    """Approves every pre_execution card; rejects ([h]alts) every post_execution card."""

    def __init__(self) -> None:
        super().__init__([])

    async def request(self, card):
        self.cards.append(card)
        if card.kind == "pre_execution":
            return ApprovalDecision("approve", "human:scenario")
        return ApprovalDecision("reject", "human:scenario")


def human() -> HumanPort:
    """A fresh scripted human for one run."""
    return HumanPort()


def run_scenario(
    root: Path, fault: str, *, adapter: Any, approvals: Any, inproc: bool = True, seed: int = 7, slot: int = 1,
    call_timeout_s: float = 0.5, modes: Mapping[str, Mode] = {}, profile_name: str = PROFILE_NAME,
    scenario_file: Path | None = None,
) -> Path:
    """Run the task under `fault` (armed at `slot`) and return the run dir (runs/<run_id> under root). `modes`
    sets required members' modes by id (bench mode allows shadow, design 4.9)."""
    # In process, WinSim runs on a ManualClock: its sleeps cost no real time, which is time_scale 0 (the same launch
    # fact, with the same shape, that `gavel run` records; out of process the server sleeps in real time, 1.0).
    scenario_path = TASK.scenario if scenario_file is None else scenario_file
    spec = winsim_spec(scenario_path, seed, time_scale=0.0 if inproc else 1.0, fault=fault, fault_slot=slot,
                       call_timeout_s=call_timeout_s)
    clock: ManualClock | None = None
    if inproc:
        clock = ManualClock()
        scenario = load_scenario(scenario_path, clock=clock, seed=seed)
        spec = dataclasses.replace(spec, inproc=build_server(scenario, fault=FaultSpec(fault, slot, seed)))
    profile = load_profile(profile_name)
    registry = local_registry([spec], artifacts=True)  # as `gavel run`: the artifact tools are on (C10)
    registry.set_definitions("toy", [], impl="local")  # --impl winsim without --toy
    run_id = new_ulid()
    log = EventLog.create(Path(root) / "runs" / run_id, run_id)
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    executor = InProcessChangeExecutor(registry, clock=clock) if clock is not None else InProcessChangeExecutor(registry)
    interceptors = required_interceptors(registry, budgets, state, executor)
    assert set(modes) <= {i.id for i in interceptors}, modes
    for i in interceptors:
        i.mode = modes.get(i.id, i.mode)  # type: ignore[misc]
    pipeline = Pipeline(
        interceptors,
        log,
        Principal(user=PRINCIPAL, host=socket.gethostname(), elevation="standard", session_id=run_id),
        approvals,
        run_mode="bench",
        tools={},
        artifacts=True,
        registry=registry,
        servers=[spec],
        adapter=adapter,
        executor=executor,
    )
    try:
        asyncio.run(run(
            TASK.task, profile=profile, port=pipeline, log=log, principal=PRINCIPAL, budgets=budgets,
            budget_state=state, extra_fingerprint={"profile_name": profile_name, "toy": False},
        ))
    finally:
        log.close()
    return log.run_dir

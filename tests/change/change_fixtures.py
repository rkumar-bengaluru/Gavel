"""Shared set-up for the ChangeExecutor tests (Task 10): an in-process WinSim on a ManualClock behind a real
Pipeline, and the same calls replayed through ReplayChangeExecutor over the recording."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, ToolCall
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")


@dataclass
class Live:
    pipeline: Pipeline
    executor: InProcessChangeExecutor
    log: EventLog
    clock: ManualClock
    spec: ServerSpec
    state: Any  # the WinSim state behind the server, for tests that change it directly


def _spec(clock: ManualClock) -> tuple[ServerSpec, Any]:
    scenario = load_scenario(WINSIM_SCENARIO, clock=clock, seed=7)
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      inproc=build_server(scenario))
    return spec, scenario.state


async def _start(pipeline: Pipeline) -> None:
    """run.started (so a replay finds config.port.executor), then agent_startup, as the loop does."""
    await pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": pipeline.fingerprint()}}})
    await pipeline.agent_startup()


async def live(tmp_path: Path, name: str = "live") -> Live:
    clock = ManualClock()
    spec, state = _spec(clock)
    registry = local_registry([spec])
    log = EventLog.create(tmp_path / name)
    executor = InProcessChangeExecutor(registry, clock=clock)
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor), log, PRINCIPAL, None,
        registry=registry, servers=[spec], executor=executor,
    )
    await _start(pipeline)
    return Live(pipeline, executor, log, clock, spec, state)


async def replay(tmp_path: Path, rec: Live, name: str = "replay") -> tuple[Pipeline, ReplayChangeExecutor]:
    registry = local_registry([rec.spec])
    log = EventLog.create(tmp_path / name)
    executor = ReplayChangeExecutor(registry, rec.log.events)
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor), log, PRINCIPAL, None, "replay",
        registry=registry, servers=[rec.spec], recorded=rec.log.events, recorded_blobs=rec.log.blobs,
        executor=executor,
    )
    await _start(pipeline)
    return pipeline, executor


def call(registry: Any, name: str, args: dict, call_id: str = "c1") -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id=call_id, name=name, args=args), registry.manifest((WAM, name)))

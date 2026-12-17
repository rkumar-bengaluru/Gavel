"""Record a scripted run of a 2x2 arm (M6 D8) the way `gavel run` records it, so replay_exact can read it: the arm's
test profile (`arm_overrides`, P5) recorded as profile_overrides, the core and artifact tools on, the toy on, and
optionally one WinSim server."""

from __future__ import annotations

from pathlib import Path

from conftest import FakeAdapter, ScriptedApprovalPort

from fakes import arm_overrides
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import Event, EventLog
from gavel.core.loop import RunResult, run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ModelRequest, ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.servers import ServerSpec

PROFILE = "test-frontier"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


def call(name: str, args: dict, id: str = "c1") -> ToolCallReq:
    return ToolCallReq(id=id, name=name, args=args, raw_args=None, parse_error=None)


async def record_arm(
    run_dir: Path, arm: str, script: list, *, server: ServerSpec | None = None, budgets: Budgets | None = None,
    extra: dict | None = None, bypass: dict | None = None, approvals: list | None = None,
) -> tuple[RunResult, EventLog, FakeAdapter]:
    overrides = arm_overrides(arm) | (extra or {})
    profile = load_profile(PROFILE, overrides)
    if bypass:  # a profile validation would refuse: the step driver must still fail closed on it
        profile = profile.model_copy(update=bypass)
    servers = [server] if server is not None else []
    reg = local_registry(servers, artifacts=True, core=True)
    state, budgets = BudgetState(), budgets or Budgets(tokens=profile.token_budget)
    log = EventLog.create(run_dir, run_dir.name)
    adapter = FakeAdapter(profile, script)
    ex = InProcessChangeExecutor(reg)
    port = Pipeline(required_interceptors(reg, budgets, state, ex), log, PRINCIPAL, ScriptedApprovalPort(approvals or []),
                    tools={n: fn for n, (_, fn) in TOOLS.items()}, artifacts=True, registry=reg, servers=servers,
                    adapter=adapter, executor=ex)
    try:
        result = await run("task", profile=profile, port=port, log=log, principal="u", budgets=budgets,
                           budget_state=state,
                           extra_fingerprint={"profile_name": PROFILE, "profile_overrides": dict(sorted(overrides.items()))})
    finally:
        log.close()
    return result, log, adapter


def of_kind(log: EventLog, kind: str, step_id: str | None = None) -> list[Event]:
    return [e for e in log.events if e.kind == kind and (step_id is None or e.step_id == step_id)]


def exposure(log: EventLog, step_id: str) -> dict:
    """The exposure of that step's single call."""
    (ev,) = [e for e in of_kind(log, kinds.CONTEXT_RENDERED, step_id) if e.payload.get("phase") == "single"]
    return ev.payload["exposure"]


def offered(req: ModelRequest) -> list[str]:
    return [t.name for t in req.tools]

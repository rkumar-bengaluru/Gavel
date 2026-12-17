"""WinSim catalogue mode through gavel (M6 D18, P10): the full model-visible WAM catalogue is visible except the two
tools awaiting VM proof, the mode is a launch fact in the fingerprint, and a catalogue-mode run replays equal."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from fakes import SMALL_TEST

from gavel.bench.winsim import catalogue
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import load_manifests
from gavel.tools.proof import AWAITING_VM_PROOF
from gavel.tools.servers import winsim_spec

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE_BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "catalogue_basic.yaml"
WAM = "windows-admin-mcp"
PROFILE = "test-frontier"
MANIFESTS = load_manifests(MANIFEST_ROOT)
MODEL_VISIBLE_WAM = {t for (s, t), m in MANIFESTS.items() if s == WAM and m.model_visible}
NO_HANG_S = 60.0


def call(i: int, name: str, args: dict) -> ToolCallReq:
    return ToolCallReq(id=f"c{i}", name=name, args=args, raw_args=None, parse_error=None)


async def _run(run_dir: Path, script: list):
    """A small-profile run over WinSim in full mode, recorded as `gavel run --impl winsim` records it (no toy)."""
    profile = load_profile(PROFILE, SMALL_TEST)  # finish needs the core tools, and they come with a small profile
    spec = winsim_spec(CATALOGUE_BASIC, 7, time_scale=0, catalogue="full")
    registry = local_registry([spec], artifacts=True, core=True)
    registry.set_definitions("toy", [], impl="local")
    state, budgets = BudgetState(), Budgets(tokens=profile.token_budget)
    ex = InProcessChangeExecutor(registry, servers=[spec])
    log = EventLog.create(run_dir, run_dir.name)
    p = Pipeline(required_interceptors(registry, budgets, state, ex), log,
                 Principal(user="u", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
                 artifacts=True, registry=registry, servers=[spec], adapter=FakeAdapter(profile, script), executor=ex)
    try:
        result = await asyncio.wait_for(
            run("what failed recently?", profile=profile, port=p, log=log, principal="u", budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": PROFILE, "toy": False, "profile_overrides": dict(SMALL_TEST)}),
            NO_HANG_S,
        )
    finally:
        log.close()
    return result, log, p


async def test_catalogue_visible_in_gavel(tmp_path):
    result, log, p = await _run(tmp_path / "01JCAT0000000000000000000A",
                                [make_response(tool_calls=[call(1, "finish", {"summary": "nothing to do"})])])
    assert result.status == "completed"
    visible = {name for name, key in p.registry.visible().items() if key[0] == WAM}
    assert visible == MODEL_VISIBLE_WAM - {t for _, t in AWAITING_VM_PROOF} and len(visible) == 22
    assert {"processes_kill", "scheduler_delete"} <= {k[1] for k in p.registry.definitions if k[0] == WAM}  # listed
    wam_categories = {MANIFESTS[(WAM, t)].category for t in MODEL_VISIBLE_WAM}
    assert len(wam_categories) == 7
    assert {e.category for e in p.catalogue} == wam_categories | {"gavel"}
    (server,) = [s for s in log.events[0].payload["fingerprint"]["config"]["port"]["servers"] if s["name"] == WAM]
    assert server["impl"] == "winsim" and server["launch"]["catalogue"] == "full"
    services = winsim_spec(CATALOGUE_BASIC, 7, time_scale=0)
    assert "catalogue" not in services.fingerprint()["launch"] and "--catalogue" not in services.argv  # P10
    assert winsim_spec(CATALOGUE_BASIC, 7, time_scale=0, catalogue="full").argv[-2:] == ("--catalogue", "full")


async def test_catalogue_mode_run_replays_equal(tmp_path):
    script = [make_response(tool_calls=[call(1, "events_query", {"logName": "System", "level": "Error"})]),
              make_response(tool_calls=[call(2, "finish", {"summary": "SimAgent Service crashed once."})])]
    result, log, _ = await _run(tmp_path / "01JCAT0000000000000000000B", script)
    assert result.status == "completed" and result.final_text == "SimAgent Service crashed once."
    (read,) = [e.payload for e in log.events if e.kind == kinds.TOOL_RESULT and e.payload.get("name") == "events_query"]
    assert not read["is_error"]
    assert json.loads(read["text"]) == json.loads(catalogue.fixture_text(catalogue.READS_DIR / "events_query.json"))
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff

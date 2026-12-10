"""Tool pinning over the live tools/list (Task 13): committed pin files, list_changed applied at batch start."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from conftest import FakeAdapter, RecordingTransport, ScriptedApprovalPort, make_response

from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, TOOLS, local_registry
from gavel.tools.manifest import ServerPin, load_manifests
from gavel.tools.pins import load_pins
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec, winsim_spec

ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
SERVER = "windows-admin-mcp"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
NO_HANG_S = 30.0
PROFILE = "qwen3-8b"


def _spec(scenario: Path = BASIC) -> ServerSpec:
    return winsim_spec(scenario, 7, time_scale=0)


def _changing_scenario(tmp_path: Path) -> Path:
    """basic.yaml plus a services_get description change after WinSim's 2nd call (config_get is the 1st)."""
    doc = yaml.safe_load(BASIC.read_text(encoding="utf-8"))
    doc["definition_changes"] = [{"after_calls": 2, "tool": "services_get", "description": "changed"}]
    path = tmp_path / "changing.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


async def _loop(run_dir: Path, spec: ServerSpec, script: list, registry: ToolRegistry | None = None):
    """A scripted run recorded the way `gavel run` records it, so replay_exact can read it."""
    profile = load_profile(PROFILE)
    reg = registry if registry is not None else local_registry([spec])
    state = BudgetState()
    log = EventLog.create(run_dir, run_dir.name)
    adapter = FakeAdapter(profile, script)
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=profile.token_budget), state), log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=adapter,
    )
    try:
        result = await asyncio.wait_for(
            run("services", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE}),
            NO_HANG_S,
        )
    finally:
        log.close()
    return result, log, adapter


def _decisions(log: EventLog, tool: str) -> dict[str, dict]:
    return {
        e.payload["interceptor"]: e.payload
        for e in log.events
        if e.kind == kinds.DECISION_MADE and e.payload["hook"] == "pre_tool_call" and e.payload["tool"] == tool
    }


def _offered(log: EventLog, step_id: str) -> list[str]:
    """The tool names in that step's model.request blob (context.rendered has no tool list)."""
    ev = next(e for e in log.events if e.kind == kinds.MODEL_REQUEST and e.step_id == step_id)
    return [t["name"] for t in log.blobs.get_json(ev.blobs["request"])["tools"]]


def _model_calls(log: EventLog) -> list[str]:
    return [e.payload["tool"] for e in log.events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("purpose") == "model_call"]


# --- shipped manifests and pins -----------------------------------------------------------------------


def test_services_read_manifests_shipped():
    ms = load_manifests(MANIFEST_ROOT)
    for tool in ("services_list", "services_get"):
        m = ms[(SERVER, tool)]
        assert (m.server, m.category, m.risk, m.model_visible) == (SERVER, "services", "read", True)
        assert (m.idempotent, m.retry_safe, m.args_policy) == (True, "idempotent", {})
        assert m.server_pin == ServerPin(package="windows-admin-mcp@1.1.0", commit="35b2c93")


async def test_committed_pins_match_winsim():
    """The guard that keeps gavel/pins/ in sync with WinSim's tools/list and the toy tools."""
    live = await Pipeline.list_definitions(_spec())
    assert load_pins(SERVER, "winsim") == pins_from_definitions(live)
    assert len(live) == 9
    toy = [ToolDefinition.from_spec("toy", spec) for spec, _ in TOOLS.values()]
    assert load_pins("toy", "local") == pins_from_definitions(toy)


def test_registry_pins_come_from_files():
    reg = local_registry([_spec()])
    assert reg.pins == load_pins("toy", "local") | load_pins(SERVER, "winsim")
    assert local_registry().pins == load_pins("toy", "local")


# --- pinned, unpinned, changed --------------------------------------------------------------------------


async def test_pinned_tools_allowed(tmp_path):
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response("done"),
    ]
    result, log, _ = await _loop(tmp_path / "r1", _spec(), script)
    assert result.status == "completed"
    assert {"services_list", "services_get", "word_count"} <= set(_offered(log, "step-1"))
    d = _decisions(log, "services_list")
    assert {d[g]["effective"] for g in ("manifest_gate@1", "tool_pin@1", "arg_validate@1")} == {"Abstain"}
    assert _model_calls(log) == ["services_list"]
    res = next(e for e in log.events if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose") == "model_call")
    assert res.actor == f"server:{SERVER}" and res.payload["is_error"] is False
    listed = [e for e in log.events if e.kind == kinds.TOOLS_LISTED]
    assert [e.payload["server"] for e in listed] == ["toy", SERVER]  # startup only: nothing changed
    assert {t["pin_status"] for e in listed for t in e.payload["tools"]} == {"ok"}


async def test_unpinned_tool_hidden_and_denied(tmp_path):
    spec = _spec()
    reg = local_registry([spec])
    reg.pins = {k: v for k, v in reg.pins.items() if k != (SERVER, "services_get")}
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_get", args={"name": "Spooler"})]),
        make_response("done"),
    ]
    result, log, _ = await _loop(tmp_path / "r1", spec, script, registry=reg)
    assert result.status == "completed"
    assert "services_get" not in _offered(log, "step-1") and "services_list" in _offered(log, "step-1")
    win = next(e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER)
    status = {t["name"]: t["pin_status"] for t in win.payload["tools"]}
    assert status["services_get"] == "unpinned" and status["services_list"] == "ok"
    d = _decisions(log, "services_get")
    assert d["manifest_gate@1"]["verdict"] == "Abstain"  # resolve() ignores pin status (rulings C9)
    assert d["tool_pin@1"]["verdict"] == "Deny" and d["tool_pin@1"]["reason"] == "tool_definition_changed"
    assert _model_calls(log) == []


async def _changed_run(run_dir: Path, scenario: Path):
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response(tool_calls=[ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})]),
        make_response("done"),
    ]
    return await _loop(run_dir, _spec(scenario), script)


async def test_list_changed_mid_run_denies(tmp_path):
    result, log, adapter = await _changed_run(tmp_path / "r1", _changing_scenario(tmp_path))
    assert result.status == "completed" and len(adapter.requests) == 3
    win = [e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER]
    assert len(win) == 2
    startup, relisted = win
    assert startup.step_id is None and relisted.step_id == "step-2"
    assert {t["name"]: t["pin_status"] for t in relisted.payload["tools"]}["services_get"] == "changed"
    assert {t["pin_status"] for t in relisted.payload["tools"] if t["name"] != "services_get"} == {"ok"}
    assert relisted.payload["impl"] == "winsim" and relisted.payload["clashes"] == []
    defs = {d["name"]: d for d in log.blobs.get_json(relisted.blobs["definitions"])}
    assert defs["services_get"]["description"] == "changed"
    # Applied at the start of step-2's batch, before any of its gates ran.
    first_gate = next(
        e for e in log.events if e.kind == kinds.DECISION_MADE and e.step_id == "step-2" and e.payload["hook"] == "pre_tool_call"
    )
    assert relisted.seq < first_gate.seq
    d = _decisions(log, "services_get")
    assert d["tool_pin@1"]["verdict"] == "Deny" and d["tool_pin@1"]["reason"] == "tool_definition_changed"
    assert _model_calls(log) == ["services_list"]
    assert "services_get" in _offered(log, "step-2")  # offered before the change was applied
    assert "services_get" not in _offered(log, "step-3") and "services_list" in _offered(log, "step-3")
    assert "services_get" not in [t.name for t in adapter.requests[2].tools]


async def test_replay_applies_recorded_tools_listed_without_transport(tmp_path):
    """In replay, the recorded mid-run tools.listed for this step is applied and re-written; nothing is listed."""
    scenario = _changing_scenario(tmp_path)
    _, rec, _ = await _changed_run(tmp_path / "r1", scenario)
    spec = _spec(scenario)
    reg = local_registry([spec])
    reg.set_definitions(SERVER, [ToolDefinition(**d) for d in _startup_defs(rec)], impl="winsim")
    log = EventLog.create(tmp_path / "replay")
    p = Pipeline([], log, PRINCIPAL, None, "replay", registry=reg, servers=[spec], recorded=rec.events,
                 recorded_blobs=rec.blobs)
    assert await p.tool_batch([], step_id="step-1") == []
    assert log.events == []  # no recorded change for step-1
    assert reg.pin_status((SERVER, "services_get")) == "ok"
    await p.tool_batch([], step_id="step-2")
    (ev,) = log.events
    recorded = next(e for e in rec.events if e.kind == kinds.TOOLS_LISTED and e.step_id == "step-2")
    assert (ev.kind, ev.step_id, ev.payload, ev.blobs) == (kinds.TOOLS_LISTED, "step-2", recorded.payload, recorded.blobs)
    assert reg.pin_status((SERVER, "services_get")) == "changed"
    assert "services_get" not in reg.visible()
    log.close()


def _startup_defs(log: EventLog) -> list[dict]:
    ev = next(e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER)
    return log.blobs.get_json(ev.blobs["definitions"])


@pytest.mark.xfail(strict=True, reason="Task 15")
async def test_list_changed_run_replays_equal(tmp_path):
    from gavel.replay.exact import replay_exact

    result, rec, _ = await _changed_run(tmp_path / "01JREC0000000000000000000A", _changing_scenario(tmp_path))
    assert result.status == "completed"
    report = await asyncio.to_thread(replay_exact, tmp_path / rec.run_id, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_relist_failure_hides_the_server_tools(tmp_path):
    """A dirty server that cannot be re-listed loses its definitions (fail closed), and that is logged."""
    reg = local_registry([_spec()])
    reg.set_definitions(SERVER, await Pipeline.list_definitions(_spec()), impl="winsim")
    assert "services_list" in reg.visible()
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**6), BudgetState()), log, PRINCIPAL,
                 ScriptedApprovalPort([]), transport=t, registry=reg)
    p.tool_lists.mark(SERVER)  # heard list_changed, but this pipeline never opened the server
    (r,) = await p.tool_batch([ToolCallReq(id="c1", name="services_list", args={})], step_id="step-1")
    ev = log.events[0]
    assert ev.kind == kinds.TOOLS_LISTED and ev.step_id == "step-1"
    assert ev.payload["server"] == SERVER and ev.payload["tools"] == [] and "exited" in ev.payload["error"]
    assert r.is_error and r.text.startswith("Tool 'services_list' is not available.")
    assert "services_list" not in reg.visible() and t.calls == []
    await p.tool_batch([], step_id="step-2")
    assert len(log.events) == len([e for e in log.events if e.step_id == "step-1"])  # the dirty set was cleared
    log.close()

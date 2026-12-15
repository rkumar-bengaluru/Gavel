"""WinSim catalogue mode (M6 D18, F1, P10): the full model-visible WAM catalogue from the pins, fixture reads, and
the mutating tools outside services refused with no state change."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.bench.winsim import catalogue
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server, init_options
from gavel.bench.winsim.state import ScenarioError, load_scenario
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import load_manifests
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.servers import winsim_spec

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "gavel" / "bench" / "winsim" / "scenarios"
CATALOGUE_BASIC = SCENARIOS / "catalogue_basic.yaml"
WAM = "windows-admin-mcp"
MODEL_VISIBLE_WAM = sorted(t for (s, t), m in load_manifests(MANIFEST_ROOT).items() if s == WAM and m.model_visible)
WAM_PINNED_DEFINITION = {k[1]: d.pin_payload() for k, d in load_pinned_definitions(WAM, "wam").items()}
SIMULATED = {"services_list", "services_get", "services_start", "services_stop"}
TODAY = [  # the services-mode listing, unchanged by M6
    "services_list", "services_get", "services_start", "services_stop", "config_get", "config_reload",
    "confirm_action", "pending_actions", "cancel_action", "sim_probe_svc_state", "sim_probe_svc_config",
    "sim_probe_svc_dependents", "sim_probe_svc_recovery", "sim_probe_svc_triggers",
    "sim_probe_svc_inventory",  # M6 D13
    "sim_probe_host_info", "sim_state_dump",
]
# Minimal valid arguments for the reads that need one.
REQUIRED = {"diagnose_service": {"name": "W32Time"}, "events_explain": {"eventId": 7031},
            "scheduler_history": {"taskName": "SimBackup"}, "processes_get": {"name": "notepad"}}


def pin_payload(d: dict) -> dict:
    """A served definition as gavel pins it: {name, description, inputSchema, annotations} (P10)."""
    return {"name": d["name"], "description": d["description"], "inputSchema": d["inputSchema"],
            "annotations": d.get("annotations")}


def _server(path: Path = CATALOGUE_BASIC, **kw):
    sc = load_scenario(path, clock=ManualClock(), seed=1)
    return sc, build_server(sc, **kw)


@asynccontextmanager
async def _connect(server):
    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server), raise_exceptions=True))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


async def _call(s: ClientSession, name: str, args: dict | None = None) -> tuple[str, bool]:
    res = await s.call_tool(name, args)
    assert len(res.content) == 1 and res.content[0].type == "text"
    return res.content[0].text, bool(res.is_error)


def _fixture(tool: str) -> str:
    return catalogue.fixture_text(catalogue.READS_DIR / f"{tool}.json")


def test_catalogue_lists_every_model_visible_wam_definition():  # F1
    assert len(MODEL_VISIBLE_WAM) == 24
    full = {d["name"]: d for d in catalogue.definitions()}
    for name in MODEL_VISIBLE_WAM:
        # WinSim's own services listing carries "execution" and no "annotations": compare pin payloads (P10)
        assert pin_payload(full[name]) == WAM_PINNED_DEFINITION[name], name
    # wam_catalogue.json is the pinned definitions of exactly the model-visible set, verbatim (D18)
    assert catalogue.wam_definitions() == [WAM_PINNED_DEFINITION[n] for n in MODEL_VISIBLE_WAM]
    names = [d["name"] for d in catalogue.definitions()]
    added = sorted(set(MODEL_VISIBLE_WAM) - SIMULATED)
    assert names == [*TODAY, *added] and len(names) == 37  # services tools first as today, then the added ones by name
    assert catalogue.fixture_reads() == set(added) - catalogue.REFUSED and len(catalogue.fixture_reads()) == 18


async def test_full_mode_serves_the_catalogue():
    _, server = _server(catalogue="full")
    async with _connect(server) as s:
        listed = (await s.list_tools()).tools
    served = [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in listed]
    assert [t["name"] for t in served] == [d["name"] for d in catalogue.definitions()]
    by_name = {t["name"]: t for t in served}
    for name in MODEL_VISIBLE_WAM:
        assert pin_payload(by_name[name]) == WAM_PINNED_DEFINITION[name], name


async def test_services_mode_unchanged():
    _, server = _server()
    async with _connect(server) as s:
        listed = (await s.list_tools()).tools
        assert [t.name for t in listed] == TODAY
        assert await _call(s, "events_query", {}) == ("MCP error -32602: Tool events_query not found", True)
    assert [d["name"] for d in catalogue.services_definitions()] == TODAY
    with pytest.raises(ValueError, match="unknown catalogue"):
        _server(catalogue="everything")


async def test_non_services_read_from_fixture(tmp_path):
    _, server = _server(catalogue="full")
    async with _connect(server) as s:
        assert await _call(s, "events_query", {"logName": "System", "level": "Error", "maxEvents": 10}) == (
            _fixture("events_query"), False)
        assert json.loads(_fixture("events_query"))[0]["Id"] == 7036  # JSON.stringify(result, null, 2) of the fixture
        for tool in sorted(catalogue.fixture_reads()):
            assert await _call(s, tool, REQUIRED.get(tool, {})) == (_fixture(tool), False), tool
        prefix = "MCP error -32602: Input validation error: Invalid arguments for tool events_query: "
        assert await _call(s, "events_query", {"maxEvents": 0}) == (
            prefix + "Too small: expected number to be >=1 at maxEvents", True)
        assert await _call(s, "events_query", {"maxEvents": 501, "level": "Bogus"}) == (
            prefix + 'Invalid option: expected one of "Critical"|"Error"|"Warning"|"Information"|"Verbose"|"All" at level\n'
            "Too big: expected number to be <=500 at maxEvents", True)
        missing = ("MCP error -32602: Input validation error: Invalid arguments for tool events_explain: "
                   "Invalid input: expected number, received undefined at eventId")
        assert await _call(s, "events_explain", {}) == (missing, True)
        assert await _call(s, "processes_get", {}) == ("Either 'name' or 'pid' must be provided.", True)
        assert await _call(s, "processes_get", {"pid": 4242}) == (_fixture("processes_get"), False)

    # a scenario's reads: override is used for that tool, the default fixtures for the rest
    (tmp_path / "mine.json").write_text(json.dumps({"text": "No events found matching the specified criteria."}),
                                        encoding="utf-8")
    path = tmp_path / "scenario.yaml"
    path.write_text(CATALOGUE_BASIC.read_text(encoding="utf-8") + "reads:\n  events_query: mine.json\n", encoding="utf-8")
    sc, server = _server(path, catalogue="full")
    assert sc.reads == {"events_query": str((tmp_path / "mine.json").resolve())}
    async with _connect(server) as s:
        assert await _call(s, "events_query") == ("No events found matching the specified criteria.", False)
        assert await _call(s, "events_summary") == (_fixture("events_summary"), False)


@pytest.mark.parametrize(("reads", "match"), [
    ("[events_query]", "reads must be a mapping"),
    ("{services_list: x.json}", "not a WinSim fixture read"),
    ("{processes_kill: x.json}", "not a WinSim fixture read"),
    ("{events_query: missing.json}", "reads.events_query"),
    ("{events_query: bad.json}", "expected an object with one key"),
])
def test_scenario_reads_checked_at_load(tmp_path, reads, match):
    (tmp_path / "bad.json").write_text('{"result": 1, "text": "x"}', encoding="utf-8")
    path = tmp_path / "s.yaml"
    path.write_text(f"services: []\nreads: {reads}\n", encoding="utf-8")
    with pytest.raises(ScenarioError, match=match):
        load_scenario(path, clock=ManualClock(), seed=1)


@pytest.mark.parametrize(("tool", "args"), [
    ("processes_kill", {"pid": 4242, "force": True}),
    ("processes_kill", {"name": "notepad"}),
    ("scheduler_delete", {"taskName": "SimBackup"}),
])
async def test_non_services_mutation_refused_no_state_change(tmp_path, tool, args):
    state_file = tmp_path / "state.json"
    sc = load_scenario(CATALOGUE_BASIC, clock=ManualClock(), seed=1)
    sc.state.save_state(state_file, wall=lambda: 0.0)
    before = state_file.read_bytes()
    server = build_server(sc, catalogue="full", after_call=lambda name: sc.state.save_state(state_file, wall=lambda: 0.0))
    async with _connect(server) as s:
        text, is_error = await _call(s, tool, args)
        assert is_error and text == f"WinSim does not simulate {tool}: the call was refused and nothing changed."
        assert await _call(s, "pending_actions") == ("No pending actions.", False)  # no confirmation was opened
    assert state_file.read_bytes() == before and sc.state.transitions == []


def _override_scenario(folder: Path, text: str) -> Path:
    folder.mkdir()
    (folder / "mine.json").write_text(json.dumps({"text": text}), encoding="utf-8")
    path = folder / "scenario.yaml"
    path.write_text(CATALOGUE_BASIC.read_text(encoding="utf-8") + "reads:\n  events_query: mine.json\n", encoding="utf-8")
    return path


def test_reads_overrides_are_a_launch_fact(tmp_path):
    """Ruling R8: override content is in the fingerprint (reads_sha256); a scenario without overrides is unchanged."""
    a = winsim_spec(_override_scenario(tmp_path / "a", "one"), 7, catalogue="full").fingerprint()["launch"]
    b = winsim_spec(_override_scenario(tmp_path / "b", "two"), 7, catalogue="full").fingerprint()["launch"]
    assert a["scenario_sha256"] == b["scenario_sha256"]  # the scenario files are byte-identical
    assert len(a["reads_sha256"]) == 64 and a["reads_sha256"] != b["reads_sha256"]
    for path in (CATALOGUE_BASIC, SCENARIOS / "basic.yaml"):
        for mode in ("services", "full"):
            launch = winsim_spec(path, 7, catalogue=mode).fingerprint()["launch"]
            assert "reads_sha256" not in launch
    assert list(winsim_spec(SCENARIOS / "basic.yaml", 7).fingerprint()["launch"]) == [
        "module", "seed", "time_scale", "require_confirmation", "scenario_sha256", "fault", "fault_slot"]


async def test_override_read_failing_at_answer_time_is_a_tool_error(tmp_path):
    path = _override_scenario(tmp_path / "s", "fine")
    _, server = _server(path, catalogue="full")
    (tmp_path / "s" / "mine.json").unlink()  # gone after load
    async with _connect(server) as s:
        assert await _call(s, "events_query") == (
            "WinSim could not read the fixture for events_query: FileNotFoundError", True)
        assert await _call(s, "events_summary") == (_fixture("events_summary"), False)  # the server still serves

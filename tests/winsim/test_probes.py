"""WinSim-only sim_* probe tools (Task 8; spec 5.3): hidden state reads for the harness, never model-visible."""

from __future__ import annotations

import json

import pytest
from test_server import FIXTURE, ROOT, SERVED, _call, _connect, _make, _with_changes

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.state import ScenarioError, load_scenario
from gavel.bench.winsim.wam_text import dump

PROBES = ["sim_probe_svc_state", "sim_probe_svc_config", "sim_probe_svc_dependents", "sim_probe_svc_recovery", "sim_probe_svc_triggers"]
# host_info: M4b-1 Task 8 (D25); svc_inventory: M6 D13 (no name argument, so not in PROBES)
SIM = [*PROBES, "sim_probe_svc_inventory", "sim_probe_host_info", "sim_state_dump"]


async def test_probe_svc_state_strings():
    _, _, server = _make()
    async with _connect(server) as s:
        text, err = await _call(s, "sim_probe_svc_state", {"name": "spooler"})
    assert not err and json.loads(text) == {"name": "Spooler", "status": "Running"}
    assert text == dump({"name": "Spooler", "status": "Running"})


async def test_probe_unknown_service_is_error():
    _, _, server = _make()
    async with _connect(server) as s:
        for tool in PROBES:
            text, err = await _call(s, tool, {"name": "NoSuchSvc"})
            assert err and text == "not_found: NoSuchSvc"


@pytest.mark.parametrize("name", ["*", "Spool?r", "Sp*"])
async def test_probe_rejects_wildcard(name):
    _, _, server = _make()
    async with _connect(server) as s:
        for tool in PROBES:
            text, err = await _call(s, tool, {"name": name})
            assert err and text == f"not_found: {name}"


async def test_probe_config_and_dependents():
    _, sc, server = _make()
    dependents = sc.state.get("Spooler").dependents
    deps = sc.state.get("Spooler").depends_on
    async with _connect(server) as s:
        cfg, _ = await _call(s, "sim_probe_svc_config", {"name": "Spooler"})
        dep, _ = await _call(s, "sim_probe_svc_dependents", {"name": "Spooler"})
    c = json.loads(cfg)
    assert list(c) == ["name", "display_name", "start_mode", "delayed_auto", "start_name", "path_name", "depends_on"]
    assert c["start_name"] == "LocalSystem" and c["path_name"] is None and c["depends_on"] == deps
    assert isinstance(c["start_mode"], str) and isinstance(c["delayed_auto"], bool)
    assert [d["name"] for d in json.loads(dep)] == dependents
    assert [d["status"] for d in json.loads(dep)] == [sc.state.get(n).status for n in dependents]


async def test_probe_recovery_and_triggers():
    _, _, server = _make()
    async with _connect(server) as s:
        rec, _ = await _call(s, "sim_probe_svc_recovery", {"name": "W32Time"})
        none, _ = await _call(s, "sim_probe_svc_recovery", {"name": "Spooler"})
        trg, _ = await _call(s, "sim_probe_svc_triggers", {"name": "W32Time"})
    r = json.loads(rec)
    assert r == {"actions": [{"type": "restart", "delay_ms": 60000}], "reset_s": 86400, "non_crash_failures": False}
    assert json.loads(none)["actions"] == []
    assert json.loads(trg) == []


async def test_probe_recovery_and_triggers_from_scenario(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text(
        "services:\n  - name: A\n    display_name: A\n    recovery_non_crash: true\n"
        "    triggers: [{type: network, action: start, subtype: first_ip}]\n",
        encoding="utf-8",
    )
    _, _, server = _make(p)
    async with _connect(server) as s:
        rec, _ = await _call(s, "sim_probe_svc_recovery", {"name": "A"})
        trg, _ = await _call(s, "sim_probe_svc_triggers", {"name": "A"})
    assert json.loads(rec)["non_crash_failures"] is True
    assert json.loads(trg) == [{"type": "network", "action": "start", "subtype": "first_ip"}]


@pytest.mark.parametrize(
    "extra",
    [
        "recovery_non_crash: 1",
        "triggers: [{type: n, action: pause, subtype: x}]",
        "triggers: [{type: n, action: start}]",
        "triggers: [{type: n, action: start, subtype: x, more: 1}]",
        "triggers: x",
    ],
)
def test_scenario_validates_recovery_and_triggers(tmp_path, extra):
    p = tmp_path / "s.yaml"
    p.write_text(f"services:\n  - name: A\n    display_name: A\n    {extra}\n", encoding="utf-8")
    with pytest.raises(ScenarioError):
        load_scenario(p, clock=ManualClock(), seed=1)


async def test_sim_calls_not_counted_for_definition_changes(tmp_path):
    p = _with_changes(tmp_path, "  - {after_calls: 1, tool: services_list, description: changed}\n")
    _, _, server = _make(p)
    async with _connect(server) as s:
        for tool in PROBES:
            await _call(s, tool, {"name": "Spooler"})
        await _call(s, "sim_state_dump", {})
        assert {t.name: t.description for t in (await s.list_tools()).tools}["services_list"] != "changed"
        await _call(s, "services_get", {"name": "Fax"})
        assert {t.name: t.description for t in (await s.list_tools()).tools}["services_list"] == "changed"


async def test_state_dump_shape():
    _, sc, server = _make()
    async with _connect(server) as s:
        await _call(s, "services_start", {"name": "wuauserv"})
        text, err = await _call(s, "sim_state_dump", {})
    d = json.loads(text)
    assert not err and text == dump(d) and list(d) == ["clock", "services", "transitions", "faults"]
    assert isinstance(d["clock"], float) and d["faults"] == []
    assert {"name": "wuauserv", "status": "Running", "start_mode": sc.state.get("wuauserv").start_mode} in d["services"]
    assert all(set(x) == {"name", "status", "start_mode"} for x in d["services"])
    assert [t["to"] for t in d["transitions"] if t["service"] == "wuauserv"] == ["StartPending", "Running"]


async def test_served_tools_wam_subset_plus_sim():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["tools"]
    expected = [t for t in fixture if t["name"] in SERVED]
    _, _, server = _make()
    async with _connect(server) as s:
        listed = await s.list_tools()
    served = [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in listed.tools]
    assert served[: len(SERVED)] == expected  # the nine, first and unchanged
    extra = served[len(SERVED) :]
    assert [t["name"] for t in extra] == SIM and all(t["name"].startswith("sim_") for t in extra)
    packaged = json.loads((ROOT / "gavel" / "bench" / "winsim" / "wam_tools.json").read_bytes())
    assert packaged == expected


def test_sim_tools_hidden_from_model():
    from gavel.tools import local_registry
    from gavel.tools.servers import ServerSpec

    spec = ServerSpec(name="windows-admin-mcp", impl="winsim", executable="", argv=(), package="p", commit=None, launch=())
    reg = local_registry([spec])
    for n in SIM:
        m = reg.manifest(("windows-admin-mcp", n))
        assert m.risk == "read" and m.model_visible is False and m.harness_read is not None
    assert not any(n.startswith("sim_") for n in reg.visible())
    assert {k[1] for k in reg.harness_reads("shutdown")} == {"sim_state_dump"}
    # Beside WinSim's own, the task and process probes the test fake serves (WinSim in M5; M4b-1 D15).
    taskproc = {f"sim_probe_{n}" for n in ("task_exists", "task_info", "task_export_xml", "task_running_instances",
                                           "proc_snapshot", "proc_alive")}
    assert {k[1] for k in reg.harness_reads("probe") if k[0] == "windows-admin-mcp"} == (
        set(PROBES) | taskproc | {"sim_probe_svc_inventory"})  # M6 D13


async def test_probe_config_depends_on_is_canonical_case(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text(
        "services:\n  - name: RpcSs\n    display_name: R\n  - name: A\n    display_name: A\n    depends_on: [rpcss]\n",
        encoding="utf-8",
    )
    _, _, server = _make(p)
    async with _connect(server) as s:
        text, _ = await _call(s, "sim_probe_svc_config", {"name": "a"})
    assert json.loads(text)["depends_on"] == ["RpcSs"]

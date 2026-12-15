"""The windows-admin-mcp manifests (Task 14): services_list, services_get, and since M3b Task 15b services_start and
services_stop are model-visible."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from gavel.intercept.pipeline import Pipeline
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import ServerPin, ToolManifest, load_manifests
from gavel.tools.servers import winsim_spec
from gavel.tools.wam import WAM_PIN

ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
DESIGN = ROOT / "docs" / "design" / "gavel-design.md"
SERVER = "windows-admin-mcp"
PIN = ServerPin(package="windows-admin-mcp@1.1.0", commit=WAM_PIN.commit[:7])
HIDDEN = {"confirm_action", "cancel_action", "config_get", "pending_actions", "audit_query", "config_reload"}
SIM = {
    "sim_probe_svc_state", "sim_probe_svc_config", "sim_probe_svc_dependents", "sim_probe_svc_recovery",
    "sim_probe_svc_triggers", "sim_state_dump",
    "sim_probe_svc_inventory",  # M6 D13
}
# M4a Task 8: the other visible WAM reads and the hidden tools of 5.7 (tests/unit/test_wam_manifests.py).
M4A = {
    "diagnose_service", "system_health", "events_query", "events_logs_list", "events_sources_list", "events_explain",
    "events_summary", "network_connections", "events_watch", "services_watch", "system_changes", "error_trends",
    "service_restarts", "processes_list", "processes_get", "processes_ports", "scheduler_list", "scheduler_get",
    "scheduler_history", "scheduler_create", "services_bulk", "scheduler_bulk", "network_ping", "network_check_port",
    "network_dns",
    "scheduler_delete", "processes_kill",  # M4a Task 9: the 5.5/5.6 worked examples, hidden by C11
}
# M4b-1 Task 7 (D15): the simulated task and process probes (the test fake now, WinSim in M5).
TASKPROC = {"sim_probe_task_exists", "sim_probe_task_info", "sim_probe_task_export_xml",
            "sim_probe_task_running_instances", "sim_probe_proc_snapshot", "sim_probe_proc_alive",
            "sim_probe_host_info",  # M4b-1 Task 8 (D25)
            "sim_action_task_restore_xml"}  # M4b-1 Task 9 (D12, P5)
ALL = {"services_list", "services_get", "services_start", "services_stop"} | HIDDEN | SIM | M4A | TASKPROC


def _manifests() -> dict[str, ToolManifest]:
    return {tool: m for (server, tool), m in load_manifests(MANIFEST_ROOT).items() if server == SERVER}


def _raw(tool: str) -> str:
    return (MANIFEST_ROOT / "windows_admin_mcp" / f"{tool}.yaml").read_text(encoding="utf-8")


def _design_5_4() -> dict:
    """The services_stop YAML block of design section 5.4."""
    text = DESIGN.read_text(encoding="utf-8")
    section = text[text.index("### 5.4 Worked example 1: `services_stop`"):]
    return yaml.safe_load(re.search(r"```yaml\n(.*?)```", section, re.DOTALL).group(1))


def test_every_windows_admin_manifest_shipped():
    ms = _manifests()
    assert set(ms) == ALL
    for m in ms.values():
        assert m.server == SERVER and m.server_pin == PIN


async def test_visible_services_tools_exactly_list_and_get():
    spec = winsim_spec(BASIC, 7, time_scale=0)
    live = await Pipeline.list_definitions(spec)
    assert {d.name for d in live} >= ALL - M4A - TASKPROC - {"audit_query"}  # every pre-M4a manifest
    reg = local_registry([spec])
    reg.set_definitions(SERVER, live, impl="winsim")
    reg.bind_enforcers(["arg_validate"])  # no Pipeline: the enforcer of `inventory` (M6 D13; R26 a)
    four = {"services_list", "services_get", "services_start", "services_stop"}
    assert set(reg.visible()) == four | {"word_count"}  # the toy server is on
    reg.set_definitions("toy", [], impl="local")
    assert set(reg.visible()) == four


def test_stop_manifest_matches_design_5_4():
    m = _manifests()["services_stop"]
    assert m.category == "services"
    assert m.risk == "destructive"
    assert m.reversibility == "inverse_op"
    assert m.native_gate == "confirm_id"
    assert m.idempotent is True and m.retry_safe == "verify_first"
    assert m.settle.deadline_s == 60
    assert m.settle.pending == ["StopPending", "ContinuePending", "PausePending"]
    assert m.settle.terminal == ["Stopped", "Running", "Paused"]
    assert m.model_visible is True
    comment = r"^model_visible: true\s+# visible in M3b: the safe-change loop exists \(Task 15b\)$"
    for tool in ("services_stop", "services_start"):
        assert re.search(comment, _raw(tool), re.MULTILINE), tool
    # Every other field is exactly the design's, server_pin without definition_sha256 (pins live in pin files).
    design = _design_5_4()
    assert design["server_pin"].pop("definition_sha256")
    # The design's example names the audited commit; the manifests follow the build pin (M4a C8).
    assert design["server_pin"]["commit"] == "35b2c93"
    design["server_pin"]["commit"] = WAM_PIN.commit[:7]
    # D17: the design's render is pseudo-syntax ({x or "none"}, {if force: ...}); the manifest's is plain fields.
    assert '{running_dependents or "none"}' in design["preview"]["render"]
    design["preview"]["render"] = m.preview.render
    assert m == ToolManifest.model_validate(design)


def test_start_manifest_mirrors_stop():
    start, stop = _manifests()["services_start"], _manifests()["services_stop"]
    assert (start.category, start.risk, start.model_visible) == ("services", "write", True)
    assert (start.reversibility, start.idempotent, start.retry_safe) == ("inverse_op", True, "verify_first")
    assert start.native_gate == "none"
    assert [i.model_dump() for i in start.inverse] == [  # M4a Task 12: the restore covers depends_on too
        {"tool": "services_stop", "harness_action": None, "args": {"name": "{name}"}, "for_each": None, "caveat": None},
        {"tool": "services_stop", "harness_action": None, "args": {"name": "{d.name}"},
         "for_each": "d in snapshot.depends_on if d.status == Stopped", "caveat": None},
    ]
    assert start.settle == stop.settle.model_copy(update={"pending": ["StartPending"], "terminal": ["Running", "Stopped"]})


def test_safety_and_config_tools_hidden():
    ms = _manifests()
    risks = {
        "confirm_action": "destructive", "cancel_action": "write", "config_reload": "destructive",
        "pending_actions": "read", "audit_query": "read", "config_get": "read",
    }
    for tool, risk in risks.items():
        assert (ms[tool].model_visible, ms[tool].risk) == (False, risk), tool
    for tool in HIDDEN:
        assert ms[tool].category == "safety", tool
    assert ms["confirm_action"].native_gate == "none"
    comments = {
        "confirm_action": "# harness-only (M3b, inside Dispatch with a valid ticket)",
        "cancel_action": "# harness-only",
        "config_reload": "# never called",
    }
    for tool, comment in comments.items():
        assert comment in _raw(tool), tool

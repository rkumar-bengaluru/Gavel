"""Manifests for every visible windows-admin-mcp read tool and the hidden tools of design 5.7 (M4a Task 8)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from gavel.tools import MANIFEST_ROOT
from gavel.tools.host_mode import WAM_MUTATING, WAM_READ_TOOLS, WAM_SERVER
from gavel.tools.manifest import ArgPolicy, Display, ToolManifest, load_manifests

ROOT = Path(__file__).resolve().parents[2]
WAM_PIN_FILE = ROOT / "gavel" / "pins" / "windows-admin-mcp.wam.json"
NETWORK_EGRESS = {"network_ping", "network_check_port", "network_dns"}  # Owner answer 2: hidden until M8
HARNESS_READS = {"config_get", "pending_actions", "audit_query"}
DEFECTIVE_READS = {"scheduler_get"}  # hidden by M4b-1 T6: always fails on real WAM (fork defect, 5.7)
VISIBLE_READS = WAM_READ_TOOLS - NETWORK_EGRESS - HARNESS_READS - DEFECTIVE_READS
# Hidden for want of a manifest (5.7). Task 9 shipped scheduler_delete and processes_kill (hidden by C11).
WITHOUT_MANIFEST = {"services_restart", "services_set_startup", "scheduler_enable", "scheduler_disable",
                    "scheduler_run"}
INVENTORY_READS = {"services_get", "diagnose_service"}  # their `name` declares `inventory` (M6 D13)
UNENFORCED = {"scheduler_delete", "processes_kill"}  # model_visible: true, hidden by unenforced fields (C11)
MUTATION = re.compile(r"Start-Service|Stop-Service|Restart-Service|Set-Service|Stop-Process|Register-|Unregister-"
                      r"|Enable-Scheduled|Disable-Scheduled|Start-Scheduled")


def _manifests() -> dict[str, ToolManifest]:
    return {tool: m for (server, tool), m in load_manifests(MANIFEST_ROOT).items() if server == WAM_SERVER}


def _raw(tool: str) -> str:
    return (MANIFEST_ROOT / "windows_admin_mcp" / f"{tool}.yaml").read_text(encoding="utf-8")


def test_every_pinned_wam_tool_has_a_manifest():
    pinned = set(json.loads(WAM_PIN_FILE.read_text(encoding="utf-8"))["tools"])
    assert len(pinned) == 42
    assert pinned - set(_manifests()) == WITHOUT_MANIFEST


def test_risk_matches_host_mode_sets():
    ms = _manifests()
    for tool in WAM_MUTATING & set(ms):
        assert ms[tool].risk != "read", tool
    for tool in WAM_READ_TOOLS:
        m = ms[tool]
        assert (m.risk, m.native_gate, m.inverse) == ("read", "none", None), tool


def test_visible_read_set_is_20():
    ms = _manifests()
    visible = {t for t, m in ms.items() if m.model_visible}
    assert len(VISIBLE_READS) == 20
    assert visible - {"services_start", "services_stop"} - UNENFORCED == VISIBLE_READS
    # arg_validate bound: the enforcer of `inventory` that the shipped bundle always has (M6 D13; R26 a)
    assert {t for t in visible if ms[t].unenforced(frozenset({"arg_validate"}))} == UNENFORCED
    for tool in VISIBLE_READS:
        m = ms[tool]
        policy = {} if tool not in INVENTORY_READS else {"name": ArgPolicy(inventory="service")}  # M6 D13
        assert (m.risk, m.native_gate, m.inverse, m.args_policy) == ("read", "none", None, policy), tool
        assert m.reversibility is None, tool
        expected = (False, "never") if tool == "events_watch" else (True, "idempotent")  # WAM keeps a watermark
        assert (m.idempotent, m.retry_safe) == expected, tool


def test_hidden_tools_per_spec_5_7():
    ms = _manifests()
    reasons = {
        "scheduler_create": "# hidden (5.7, open question 15.6): needs Gavel's argument validator (PolicyGate, M4b)",
        "services_bulk": "# hidden in v1 (5.7, open question 15.5): Start always fails; Stop/Restart always force",
        "scheduler_bulk": "# hidden in v1 (5.7, open question 15.5): patterns match across \\Microsoft\\Windows\\",
        "network_ping": "# hidden until M8 (5.7, Owner answer 2): sends traffic to a host the model chooses",
        "network_check_port": "# hidden until M8 (5.7, Owner answer 2): sends traffic to a host the model chooses",
        "network_dns": "# hidden until M8 (5.7, Owner answer 2): a DNS name can carry data out",
        "scheduler_get": "# hidden (5.7, Owner question 4): a fork defect, its script ends in an empty pipe element "
                         "(ParserError EmptyPipeElement), so it always fails on real WAM",
    }
    for tool, reason in reasons.items():
        read_only = tool in NETWORK_EGRESS | DEFECTIVE_READS
        risk = "read" if read_only else "destructive"
        assert (ms[tool].model_visible, ms[tool].risk) == (False, risk), tool
        # WAM asks for confirmation on the three destructive tools (fork diagnostics/index.ts, scheduler/index.ts).
        assert ms[tool].native_gate == ("none" if read_only else "confirm_id"), tool
        assert re.search(rf"^model_visible: false\s+{re.escape(reason)}$", _raw(tool), re.MULTILINE), tool


def test_display_keys_as_wam_spells_them():
    ms = _manifests()
    svc = {"Status": "service_status", "StartType": "service_start_mode"}
    expected = {
        "services_list": Display(enums=svc, as_list=True),
        "services_get": Display(enums=svc),
        "system_health": Display(enums={"Status": "service_status"}),  # stoppedAutoServices[].Status
        "scheduler_list": Display(enums={"State": "task_state"}, as_list=True),
        "scheduler_get": Display(enums={"State": "task_state"}),
        "processes_get": Display(enums={"PriorityClass": "process_priority"}),
        "system_changes": Display(enums={"State": "task_state"}),  # newScheduledTasks[].State
        **{t: Display(as_list=True) for t in ("processes_list", "processes_ports", "events_query", "events_logs_list",
                                              "events_sources_list", "events_summary", "network_connections",
                                              "scheduler_history")},
    }
    assert {t: m.display for t, m in ms.items() if m.display is not None} == expected
    # A TCP State is not a task state: the views never name it as one.
    assert ms["processes_ports"].display.enums == ms["network_connections"].display.enums == {}


def test_display_refuses_unknown_enum_and_field():
    with pytest.raises(ValidationError):
        Display(enums={"Status": "tcp_state"})
    with pytest.raises(ValidationError):
        Display.model_validate({"as_list": True, "extra": 1})


def test_network_tools_hidden_in_design_5_7():
    text = (ROOT / "docs" / "design" / "gavel-design.md").read_text(encoding="utf-8")
    section = text[text.index("### 5.7 "):text.index("### 5.8 ")]
    assert "`network_ping`, `network_check_port`, `network_dns`" in section
    assert "hidden until M8" in section


def _handler_bodies(root: Path) -> dict[str, str]:
    """Each tool's registration in the fork's src/modules: from its server.tool( to the next one or the file end."""
    bodies: dict[str, str] = {}
    for path in sorted((root / "src" / "modules").rglob("*.ts")):
        text = path.read_text(encoding="utf-8")
        starts = [m for m in re.finditer(r'server\.tool\(\s*"([a-z_]+)"', text)]
        for i, m in enumerate(starts):
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            bodies[m.group(1)] = text[m.start():end]
    return bodies


def test_read_tool_sources_change_nothing():
    """A grep, not a proof: it cannot catch an argument breakout (Lock 5 covers that)."""
    value = os.environ.get("GAVEL_WAM_ROOT")
    if not value:
        pytest.skip("GAVEL_WAM_ROOT is not set")
    bodies = _handler_bodies(Path(value))
    assert len(bodies) == 42
    assert MUTATION.search(bodies["services_start"])  # the grep sees a mutation where there is one
    hits = {t: MUTATION.findall(bodies[t]) for t in sorted(VISIBLE_READS) if MUTATION.search(bodies[t])}
    assert hits == {}

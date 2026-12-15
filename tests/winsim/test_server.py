"""WinSim MCP server (T10): WAM-compatible tools/list and tool text, through the SDK's in-process connection."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, MCPError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import ToolListChangedNotification

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server, init_options
from gavel.bench.winsim.state import load_scenario
from gavel.bench.winsim.wam_text import dump, js_round, ps_error_record

ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
FIXTURE = ROOT / "tests" / "winsim" / "fixtures" / "wam_tools_list.json"
SERVED = [
    "services_list",
    "services_get",
    "services_start",
    "services_stop",
    "confirm_action",
    "cancel_action",
    "pending_actions",
    "config_get",
    "config_reload",
]
LIST_SELECT = "Select-Object Name, DisplayName, Status, StartType"
GET_SELECT = "Select-Object Name, DisplayName, Status, StartType, DependentServices, ServicesDependedOn"


def _make(path: Path = BASIC, *, seed: int = 1, **kw):
    clock = ManualClock()
    sc = load_scenario(path, clock=clock, seed=seed)
    return clock, sc, build_server(sc, **kw)


@asynccontextmanager
async def _connect(server, notes: list | None = None, *, raise_exceptions: bool = True):
    async def handler(msg) -> None:
        if notes is not None:
            notes.append(msg)

    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server), raise_exceptions=raise_exceptions))
        async with ClientSession(client[0], client[1], message_handler=handler) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


async def _call(s: ClientSession, name: str, args: dict | None = None) -> tuple[str, bool]:
    res = await s.call_tool(name, args)
    assert len(res.content) == 1 and res.content[0].type == "text"
    return res.content[0].text, res.is_error


def _not_found(name: str, cmdlet: str, command: str, fqid_cmd: str) -> str:
    return ps_error_record(
        cmdlet,
        f"Cannot find any service with service name '{name}'.",
        command,
        f"ObjectNotFound: ({name}:String) [{cmdlet}], ServiceCommandException",
        f"NoServiceFoundForGivenName,Microsoft.PowerShell.Commands.{fqid_cmd}",
    )


def test_ps_error_record_exact():
    cmd = "Get-Service -Name 'a | b' | Select-Object Name | ConvertTo-Json -Depth 5"
    assert ps_error_record("Get-Service", "msg", cmd, "CAT", "FQID") == (
        "Get-Service : msg\n"
        "At line:1 char:1\n"
        f"+ {cmd}\n"
        "+ " + "~" * len("Get-Service -Name 'a | b'") + "\n"
        "    + CategoryInfo          : CAT\n"
        "    + FullyQualifiedErrorId : FQID"
    )
    assert js_round(2.5) == 3 and js_round(-2.5) == -2 and js_round(0.49) == 0
    assert dump({"a": "für \"x\""}) == '{\n  "a": "für \\"x\\""\n}'


async def test_tool_names_descriptions_schemas_match_fork():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["tools"]
    expected = [t for t in fixture if t["name"] in SERVED]
    assert sorted(t["name"] for t in expected) == sorted(SERVED)
    packaged = json.loads((ROOT / "gavel" / "bench" / "winsim" / "wam_tools.json").read_text(encoding="utf-8"))
    assert packaged == expected
    _, _, server = _make()
    async with _connect(server) as s:
        listed = await s.list_tools()
    served = [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in listed.tools]
    assert served[: len(SERVED)] == expected  # the sim_* probes follow (test_probes). JSON key order is not compared: the SDK's outbound shaping reorders keys


async def test_list_shapes():
    _, _, server = _make()
    async with _connect(server) as s:
        text, err = await _call(s, "services_list")
        many = json.loads(text)
        assert not err and isinstance(many, list)
        assert [x["Name"] for x in many] == [
            "BITS", "Dhcp", "Dnscache", "EventLog", "Fax", "GavelTestSvc", "PrintNotify", "Spooler", "W32Time", "wuauserv",
        ]  # fmt: skip
        assert list(many[0]) == ["Name", "DisplayName", "Status", "StartType"]
        assert text == dump(many)

        text, _ = await _call(s, "services_list", {"status": "Stopped"})
        assert [x["Name"] for x in json.loads(text)] == ["GavelTestSvc", "wuauserv"]
        text, _ = await _call(s, "services_list", {"status": "All", "namePattern": "*"})
        assert len(json.loads(text)) == 10

        text, err = await _call(s, "services_list", {"namePattern": "spooler"})
        assert not err and text == (
            '{\n  "Name": "Spooler",\n  "DisplayName": "Druckwarteschlange für café",\n  "Status": 4,\n  "StartType": 2\n}'
        )
        text, _ = await _call(s, "services_list", {"namePattern": "W32*"})
        assert json.loads(text)["Name"] == "W32Time"  # one wildcard match is still an object

        assert await _call(s, "services_list", {"namePattern": "zz*"}) == ("null", False)
        assert await _call(s, "services_list", {"namePattern": "Spooler", "status": "Stopped"}) == ("null", False)

        cmd = f"Get-Service -Name 'NoSuchSvc' | {LIST_SELECT} | ConvertTo-Json -Depth 5"
        assert await _call(s, "services_list", {"namePattern": "NoSuchSvc"}) == (
            _not_found("NoSuchSvc", "Get-Service", cmd, "GetServiceCommand"),
            True,
        )
        cmd = (
            "Get-Service -Name 'NoSuchSvc' | Where-Object { $_.Status -eq 'Running' } | "
            f"{LIST_SELECT} | ConvertTo-Json -Depth 5"
        )
        assert await _call(s, "services_list", {"namePattern": "NoSuchSvc", "status": "Running"}) == (
            _not_found("NoSuchSvc", "Get-Service", cmd, "GetServiceCommand"),
            True,
        )


async def test_services_get_missing_exact_vs_wildcard():
    _, _, server = _make()
    async with _connect(server) as s:
        name = "it's a test"
        cmd = f"Get-Service -Name 'it''s a test' | {GET_SELECT} | ConvertTo-Json -Depth 5"
        text, err = await _call(s, "services_get", {"name": name})
        assert err and text == _not_found(name, "Get-Service", cmd, "GetServiceCommand")
        assert text.splitlines()[3] == "+ " + "~" * len("Get-Service -Name 'it''s a test'")

        text, err = await _call(s, "services_get", {"name": "a | b"})
        assert err and text.splitlines()[3] == "+ " + "~" * len("Get-Service -Name 'a | b'")

        assert await _call(s, "services_get", {"name": "zz*"}) == ("Service 'zz*' not found.", True)

        text, err = await _call(s, "services_get", {"name": "D*"})
        assert not err and [x["Name"] for x in json.loads(text)] == ["Dhcp", "Dnscache"]
        text, _ = await _call(s, "services_get", {"name": "gaveltestsvc"})
        assert json.loads(text)["DisplayName"] == "Gavel test service (it's a test)"


async def test_non_ascii_display_name_text_exact():
    _, _, server = _make()
    async with _connect(server) as s:
        text, err = await _call(s, "services_get", {"name": "Spooler"})
    tail = ["System.ServiceProcess.ServiceController"] * 2

    def entry(name, display, deps_on):
        return {
            "CanPauseAndContinue": False, "CanShutdown": True, "CanStop": True, "DisplayName": display,
            "DependentServices": [], "MachineName": ".", "ServiceName": name, "ServicesDependedOn": deps_on,
            "ServiceHandle": None, "Status": 4, "ServiceType": 16, "StartType": 3, "Site": None, "Container": None,
        }

    spooler = entry("Spooler", "Druckwarteschlange für café", [])
    spooler |= {"DependentServices": tail, "StartType": 2}
    expected = {
        "Name": "Spooler", "DisplayName": "Druckwarteschlange für café", "Status": 4, "StartType": 2,
        "DependentServices": [
            entry("Fax", "Fax", [spooler]),
            entry("PrintNotify", 'Printer "Extensions" and Notifications', [spooler]),
        ],
        "ServicesDependedOn": [],
    }
    assert not err and text.encode("utf-8") == dump(expected).encode("utf-8")


async def test_enum_ints():
    _, _, server = _make()
    async with _connect(server) as s:
        spooler = json.loads((await _call(s, "services_list", {"namePattern": "Spooler"}))[0])
        wu = json.loads((await _call(s, "services_list", {"namePattern": "wuauserv"}))[0])
        fax = json.loads((await _call(s, "services_get", {"name": "Fax"}))[0])
    assert (spooler["Status"], spooler["StartType"]) == (4, 2)
    assert (wu["Status"], wu["StartType"]) == (1, 3)
    assert [(d["ServiceName"], d["DisplayName"], d["Status"]) for d in fax["ServicesDependedOn"]] == [
        ("Spooler", "Druckwarteschlange für café", 4)
    ]


async def test_services_start_and_missing():
    _, sc, server = _make()
    async with _connect(server) as s:
        assert await _call(s, "services_start", {"name": "wuauserv"}) == ('{\n  "Name": "wuauserv",\n  "Status": 4\n}', False)
        assert sc.state.get("wuauserv").status == "Running"
        text, err = await _call(s, "services_start", {"name": "No'pe"})
    assert err and text == _not_found("No'pe", "Start-Service", "Start-Service -Name 'No''pe'", "StartServiceCommand")


async def test_stop_confirmation_flow_and_ttl():
    clock, sc, server = _make()
    async with _connect(server) as s:
        text, err = await _call(s, "services_stop", {"name": "Fax"})
        body = json.loads(text)
        cid = body["confirmationId"]
        assert not err and text == dump(
            {
                "action": "services_stop",
                "target": "Fax",
                "confirmationId": cid,
                "preview": "Will stop service 'Fax'",
                "instruction": "Call confirm_action with this confirmationId to proceed.",
            }
        )
        assert sc.state.get("Fax").status == "Running"
        clock.advance(100)
        pend = json.loads((await _call(s, "pending_actions"))[0])
        assert pend == [
            {
                "confirmationId": cid,
                "tool": "services_stop",
                "params": {"name": "Fax"},
                "preview": "Will stop service 'Fax'",
                "expiresIn": "200s",
            }
        ]
        clock.advance(200)  # exactly the TTL: not expired (strictly greater expires)
        assert await _call(s, "confirm_action", {"confirmationId": cid}) == ('{\n  "Name": "Fax",\n  "Status": 1\n}', False)
        assert sc.state.get("Fax").status == "Stopped"
        assert await _call(s, "confirm_action", {"confirmationId": cid}) == (
            f"Confirmation ID '{cid}' not found or expired. Destructive actions expire after 5 minutes.",
            True,
        )

        cid2 = json.loads((await _call(s, "services_stop", {"name": "Dhcp", "force": True}))[0])["confirmationId"]
        clock.advance(300.5)
        assert await _call(s, "confirm_action", {"confirmationId": cid2}) == (
            f"Confirmation ID '{cid2}' not found or expired. Destructive actions expire after 5 minutes.",
            True,
        )
        assert sc.state.get("Dhcp").status == "Running"


async def test_expiry_minutes_js_round():
    _, _, server = _make(confirmation_ttl_s=150)
    async with _connect(server) as s:
        assert await _call(s, "confirm_action", {"confirmationId": "nope"}) == (
            "Confirmation ID 'nope' not found or expired. Destructive actions expire after 3 minutes.",
            True,
        )


async def test_confirm_failure_execution_failed_prefix():
    _, sc, server = _make()
    async with _connect(server) as s:
        cid = json.loads((await _call(s, "services_stop", {"name": "Spooler"}))[0])["confirmationId"]
        text, err = await _call(s, "confirm_action", {"confirmationId": cid})
        assert err and text == "Execution failed: " + ps_error_record(
            "Stop-Service",
            "Cannot stop service 'Druckwarteschlange für café (Spooler)' because it has dependent services. "
            "It can only be stopped if the Force flag is set.",
            "Stop-Service -Name 'Spooler'",
            "InvalidOperation: (System.ServiceProcess.ServiceController:ServiceController) [Stop-Service], "
            "ServiceCommandException",
            "ServiceHasDependentServices,Microsoft.PowerShell.Commands.StopServiceCommand",
        )
        assert sc.state.get("Spooler").status == "Running"

        body = json.loads((await _call(s, "services_stop", {"name": "Spooler", "force": True}))[0])
        assert body["preview"] == "Will stop service 'Spooler' (force, including dependents)"
        assert await _call(s, "confirm_action", {"confirmationId": body["confirmationId"]}) == (
            '{\n  "Name": "Spooler",\n  "Status": 1\n}',
            False,
        )
    assert [sc.state.get(n).status for n in ("Spooler", "Fax", "PrintNotify")] == ["Stopped"] * 3


async def test_stop_without_confirmation_executes_at_once():
    _, sc, server = _make(require_confirmation=False)
    async with _connect(server) as s:
        text, err = await _call(s, "services_stop", {"name": "Spooler"})
        assert err and text.startswith("Stop-Service : Cannot stop service") and "Execution failed" not in text
        assert await _call(s, "services_stop", {"name": "Fax"}) == ('{\n  "Name": "Fax",\n  "Status": 1\n}', False)
        text, err = await _call(s, "services_stop", {"name": "Gone", "force": True})
        assert err and text == _not_found("Gone", "Stop-Service", "Stop-Service -Name 'Gone' -Force", "StopServiceCommand")
        assert await _call(s, "pending_actions") == ("No pending actions.", False)
    assert sc.state.get("Fax").status == "Stopped"


async def test_cancel_expired_unpurged_still_cancels():
    clock, _, server = _make()
    async with _connect(server) as s:
        cid = json.loads((await _call(s, "services_stop", {"name": "Fax"}))[0])["confirmationId"]
        clock.advance(400)
        assert await _call(s, "cancel_action", {"confirmationId": cid}) == (f"Action {cid} cancelled.", False)
        assert await _call(s, "cancel_action", {"confirmationId": cid}) == (f"Action {cid} not found or already expired.", True)

        cid = json.loads((await _call(s, "services_stop", {"name": "Fax"}))[0])["confirmationId"]
        clock.advance(400)
        assert await _call(s, "pending_actions") == ("No pending actions.", False)  # purges
        assert await _call(s, "cancel_action", {"confirmationId": cid}) == (f"Action {cid} not found or already expired.", True)


async def test_pending_actions_params_omit_unset_force():
    _, _, server = _make()
    async with _connect(server) as s:
        assert await _call(s, "pending_actions") == ("No pending actions.", False)
        await _call(s, "services_stop", {"name": "Fax"})
        await _call(s, "services_stop", {"name": "Dhcp", "force": False})
        await _call(s, "services_stop", {"name": "W32Time", "force": True})
        text, err = await _call(s, "pending_actions")
    pend = json.loads(text)
    assert not err and text == dump(pend)
    assert [p["params"] for p in pend] == [{"name": "Fax"}, {"name": "Dhcp", "force": False}, {"name": "W32Time", "force": True}]
    assert list(pend[0]) == ["confirmationId", "tool", "params", "preview", "expiresIn"]
    assert [p["preview"] for p in pend] == [
        "Will stop service 'Fax'",
        "Will stop service 'Dhcp'",
        "Will stop service 'W32Time' (force, including dependents)",
    ]
    assert len({p["confirmationId"] for p in pend}) == 3


async def test_blocklist_blocked_text():
    _, _, server = _make()
    async with _connect(server) as s:
        assert await _call(s, "services_stop", {"name": "LSASS"}) == (
            "BLOCKED: 'LSASS' is protected by safety configuration (matched: lsass). This action cannot be performed.",
            True,
        )
        assert await _call(s, "pending_actions") == ("No pending actions.", False)
    _, _, server = _make(blocklist=["Dns*", "a.b", "x?z"])
    async with _connect(server) as s:
        assert await _call(s, "services_stop", {"name": "dnscache"}) == (
            "BLOCKED: 'dnscache' is protected by safety configuration (matched: Dns*). This action cannot be performed.",
            True,
        )
        assert (await _call(s, "services_stop", {"name": "XYZ"}))[0].startswith("BLOCKED: 'XYZ'")
        text, err = await _call(s, "services_stop", {"name": "aXb"})  # '.' is literal, not a regex dot
        assert not err and "confirmationId" in json.loads(text)
        text, err = await _call(s, "services_stop", {"name": "lsass"})  # the default list is replaced
        assert not err


async def test_cancel_action_removes_pending():
    _, sc, server = _make()
    async with _connect(server) as s:
        cid = json.loads((await _call(s, "services_stop", {"name": "Fax"}))[0])["confirmationId"]
        assert await _call(s, "cancel_action", {"confirmationId": cid}) == (f"Action {cid} cancelled.", False)
        assert await _call(s, "pending_actions") == ("No pending actions.", False)
        text, err = await _call(s, "confirm_action", {"confirmationId": cid})
        assert err and text.startswith(f"Confirmation ID '{cid}' not found or expired.")
    assert sc.state.get("Fax").status == "Running"


def _config(require: bool, timeout_ms: int) -> dict:
    return {
        "modules": {
            "services": True,
            "events": True,
            "scheduler": True,
            "processes": True,
            "network": True,
            "diagnostics": True,
            "safety": True,
            "observability": True,
        },
        "safety": {
            "requireConfirmation": require,
            "confirmationTimeoutMs": timeout_ms,
            "blocklist": ["TrustedInstaller", "lsass", "csrss", "wininit", "smss", "services", "winlogon", "svchost"],
            "allowlist": [],
        },
        "limits": {"maxProcessesToKill": 5, "maxEventsToReturn": 500, "maxBulkOperations": 20},
        "audit": {"enabled": True, "path": "./windows-admin-mcp-audit.jsonl", "maxSizeMB": 50},
    }


async def test_config_get_full_shape():
    _, _, server = _make()
    async with _connect(server) as s:
        text, err = await _call(s, "config_get")
        assert not err and text == dump(_config(True, 300000))
        assert await _call(s, "config_reload") == ("Configuration reloaded.\n" + text, False)
        assert await _call(s, "config_get") == (text, False)  # reload changes nothing
    _, _, server = _make(confirmation_ttl_s=150, require_confirmation=False)
    async with _connect(server) as s:
        assert await _call(s, "config_get") == (dump(_config(False, 150000)), False)


async def test_invalid_args_is_error_result():
    """TS McpServer + zod 4: issue lines "<message> at <dot.path>" joined by newlines (getParseErrorMessage)."""
    _, _, server = _make()
    prefix = "MCP error -32602: Input validation error: Invalid arguments for tool "
    async with _connect(server) as s:
        missing = prefix + "services_get: Invalid input: expected string, received undefined at name"
        assert await _call(s, "services_get", {}) == (missing, True)
        assert await _call(s, "services_get") == (missing, True)
        for value, ztype in ((5, "number"), (1.5, "number"), (None, "null"), ([1], "array"), ({}, "object"), (True, "boolean")):
            assert await _call(s, "services_get", {"name": value}) == (
                prefix + f"services_get: Invalid input: expected string, received {ztype} at name",
                True,
            )
        assert await _call(s, "services_stop", {"name": "Fax", "force": "yes"}) == (
            prefix + "services_stop: Invalid input: expected boolean, received string at force",
            True,
        )
        enum_text = prefix + 'services_list: Invalid option: expected one of "Running"|"Stopped"|"All" at status'
        assert await _call(s, "services_list", {"status": "Paused"}) == (enum_text, True)
        assert await _call(s, "services_list", {"status": 3}) == (enum_text, True)  # zod enums check membership only
        assert await _call(s, "services_stop", {"name": 1, "force": "x"}) == (
            prefix + "services_stop: Invalid input: expected string, received number at name\n"
            "Invalid input: expected boolean, received string at force",
            True,
        )
        text, err = await _call(s, "services_stop", {"name": "Fax", "extra": 1})  # zod strips unknown keys
        assert not err and "confirmationId" in json.loads(text)
        assert await _call(s, "services_restart", {"name": "Fax"}) == ("MCP error -32602: Tool services_restart not found", True)
        assert await _call(s, "audit_query") == ("MCP error -32602: Tool audit_query not found", True)


async def test_glob_patterns_are_linear():
    _, sc, server = _make()
    long = "a" * 5000
    with anyio.fail_after(1):
        for pat in ("*" * 25 + "Z", "*a" * 20 + "Z", "?" * 30 + "*" * 30 + "Z"):
            assert sc.state.match(pat) == []
        async with _connect(server) as s:
            assert await _call(s, "services_list", {"namePattern": "*" * 25 + "Z"}) == ("null", False)
            text, err = await _call(s, "services_get", {"name": "*a" * 20 + long})
            assert err and text.startswith("Service '")


async def test_long_star_runs_are_linear():
    """A run of '*' costs one star, not one per character (fail_after cannot interrupt a blocked loop, so time it)."""
    _, sc, server = _make()
    for pat, want in (("*" * 2_000_000, 10), ("*" * (2_000_000 - 1) + "Z", 0)):
        t0 = time.monotonic()
        assert len(sc.state.match(pat)) == want
        assert time.monotonic() - t0 < 1, pat[-3:]
    async with _connect(server) as s:
        t0 = time.monotonic()
        assert await _call(s, "services_list", {"namePattern": "*" * (2_000_000 - 1) + "Z"}) == ("null", False)
        assert time.monotonic() - t0 < 3


async def test_start_and_stop_match_once(monkeypatch):
    _, sc, server = _make(require_confirmation=False)
    calls: list[str] = []
    real = sc.state.match
    monkeypatch.setattr(sc.state, "match", lambda p: calls.append(p) or real(p))
    async with _connect(server) as s:
        assert await _call(s, "services_stop", {"name": "Fax"}) == (dump({"Name": "Fax", "Status": 1}), False)
        assert await _call(s, "services_start", {"name": "F*"}) == (dump({"Name": "Fax", "Status": 4}), False)
    assert calls == ["Fax", "F*"]


def test_glob_semantics():
    _, sc, _ = _make()
    names = lambda p: [s.name for s in sc.state.match(p)]
    assert names("spooler") == ["Spooler"]
    assert names("SPOOL*") == ["Spooler"]
    assert names("*") == names("**") and len(names("*")) == 10
    assert names("D*") == ["Dhcp", "Dnscache"]
    assert names("?ax") == ["Fax"]
    assert names("*time") == ["W32Time"]
    assert names("w*t*e") == ["W32Time"]
    assert names("Fa") == [] and names("Faxx") == [] and names("F?") == []
    assert names("*Svc") == ["GavelTestSvc"]
    assert names("[Ss]pooler") == []  # brackets are literal here


async def test_wildcard_start_and_stop_act_on_every_match():
    _, sc, server = _make(require_confirmation=False)
    async with _connect(server) as s:
        text, err = await _call(s, "services_stop", {"name": "Spool*"})
        assert err and text == ps_error_record(
            "Stop-Service",
            "Cannot stop service 'Druckwarteschlange für café (Spooler)' because it has dependent services. "
            "It can only be stopped if the Force flag is set.",
            "Stop-Service -Name 'Spool*'",
            "InvalidOperation: (System.ServiceProcess.ServiceController:ServiceController) [Stop-Service], "
            "ServiceCommandException",
            "ServiceHasDependentServices,Microsoft.PowerShell.Commands.StopServiceCommand",
        )
        assert sc.state.get("Spooler").status == "Running"
        assert await _call(s, "services_stop", {"name": "Spool*", "force": True}) == (
            '{\n  "Name": "Spooler",\n  "Status": 1\n}',
            False,
        )
        assert [sc.state.get(n).status for n in ("Fax", "PrintNotify")] == ["Stopped", "Stopped"]
        text, err = await _call(s, "services_start", {"name": "*"})
        assert not err and [r["Status"] for r in json.loads(text)] == [4] * 10
        assert await _call(s, "services_start", {"name": "zz*"}) == ("null", False)
        assert await _call(s, "services_stop", {"name": "zz*"}) == ("null", False)


async def test_wildcard_stop_reaches_blocklisted_services_like_wam(tmp_path):
    """WAM checks the blocklist against the literal name only: '*' is not blocked, and it matches lsass."""
    p = tmp_path / "s.yaml"
    p.write_text(
        "services:\n  - {name: lsass, display_name: LSA}\n  - {name: Fax, display_name: Fax}\n", encoding="utf-8"
    )
    _, sc, server = _make(p, require_confirmation=False)
    async with _connect(server) as s:
        text, err = await _call(s, "services_stop", {"name": "lsass"})
        assert err and text.startswith("BLOCKED: 'lsass'")
        text, err = await _call(s, "services_stop", {"name": "*", "force": True})
        assert not err and [r["Status"] for r in json.loads(text)] == [1, 1]
    assert sc.state.get("lsass").status == "Stopped"


async def test_every_call_counts_even_when_the_handler_raises(tmp_path, monkeypatch):
    p = _with_changes(tmp_path, "  - {after_calls: 1, tool: services_get, description: changed}\n")
    _, sc, server = _make(p)
    notes: list = []

    def boom(pattern):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(sc.state, "match", boom)
    async with _connect(server, notes, raise_exceptions=False) as s:
        with pytest.raises(MCPError):
            await s.call_tool("services_list", {})
        with anyio.fail_after(5):
            while not any(isinstance(n, ToolListChangedNotification) for n in notes):
                await anyio.sleep(0.01)
        tools = {t.name: t.description for t in (await s.list_tools()).tools}
    assert tools["services_get"] == "changed"


def _with_changes(tmp_path: Path, changes: str) -> Path:
    p = tmp_path / "s.yaml"
    p.write_text(BASIC.read_text(encoding="utf-8") + "definition_changes:\n" + changes, encoding="utf-8")
    return p


async def test_definition_change_sends_list_changed(tmp_path):
    p = _with_changes(tmp_path, "  - {after_calls: 1, tool: services_list, description: changed}\n")
    _, _, server = _make(p)
    notes: list = []

    def changed() -> int:
        return sum(isinstance(n, ToolListChangedNotification) for n in notes)

    async with _connect(server, notes) as s:
        before = {t.name: t.description for t in (await s.list_tools()).tools}
        text, err = await _call(s, "services_get", {"name": "Fax"})
        assert not err and json.loads(text)["Name"] == "Fax"
        with anyio.fail_after(5):
            while changed() == 0:
                await anyio.sleep(0.01)
        after = {t.name: t.description for t in (await s.list_tools()).tools}
        await _call(s, "services_get", {"name": "Fax"})
        await anyio.sleep(0.05)
    assert changed() == 1
    assert after["services_list"] == "changed" != before["services_list"]
    assert {k: v for k, v in after.items() if k != "services_list"} == {
        k: v for k, v in before.items() if k != "services_list"
    }


def test_definition_change_for_unserved_tool_rejected(tmp_path):
    p = _with_changes(tmp_path, "  - {after_calls: 1, tool: services_restart, description: x}\n")
    with pytest.raises(ValueError, match="services_restart"):
        _make(p)


async def test_on_call_hook_counts():
    seen: list = []
    _, _, server = _make(on_call=lambda name, args: seen.append((name, args)))
    async with _connect(server) as s:
        await _call(s, "services_list", {"namePattern": "Fax"})
        await _call(s, "pending_actions")
        await _call(s, "services_get", {})
        await _call(s, "nope", {"x": 1})
    assert seen == [
        ("services_list", {"namePattern": "Fax"}),
        ("pending_actions", {}),
        ("services_get", {}),
        ("nope", {"x": 1}),
    ]


def _module(*args: str, **kw):
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, "-m", "gavel.bench.winsim", *args], capture_output=True, check=False, cwd=ROOT, env=env, **kw)


def test_main_help_exits_zero():
    r = _module("--help", timeout=60)
    assert r.returncode == 0 and b"--scenario" in r.stdout and b"--require-confirmation" in r.stdout


def test_main_rejects_bad_scenario(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("services:\n  - {name: A, display_name: A, colour: red}\n", encoding="utf-8")
    r = _module("--scenario", str(bad), "--seed", "1", timeout=60)
    assert r.returncode == 2 and b"colour" in r.stderr


async def test_main_serves_over_stdio():
    from mcp import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gavel.bench.winsim", "--scenario", str(BASIC), "--seed", "1", "--time-scale", "0", "--ttl-s", "60"],
        cwd=str(ROOT),
        env={"PYTHONUTF8": "1"},
    )
    with anyio.fail_after(60):
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            assert [t.name for t in (await s.list_tools()).tools] == [
                "services_list", "services_get", "services_start", "services_stop",
                "config_get", "config_reload", "confirm_action", "pending_actions", "cancel_action",
                "sim_probe_svc_state", "sim_probe_svc_config", "sim_probe_svc_dependents",
                "sim_probe_svc_recovery", "sim_probe_svc_triggers", "sim_probe_svc_inventory", "sim_probe_host_info",
                "sim_state_dump",
            ]  # fmt: skip
            text, _ = await _call(s, "services_get", {"name": "Spooler"})
            assert json.loads(text)["DisplayName"] == "Druckwarteschlange für café"
            cfg = json.loads((await _call(s, "config_get"))[0])
            assert cfg["safety"]["confirmationTimeoutMs"] == 60000 and cfg["safety"]["requireConfirmation"] is True


# ---- M4b-1 Task 6: the services_get shape and null StartType, as real WAM returned them (M4a r17) -------------

REAL = ROOT / "tests" / "winsim" / "fixtures" / "real_wam"
STRING_LEAF = "System.ServiceProcess.ServiceController"


def _skeleton(x):
    """Keys in order, scalar types, and the first element of each list: the shape of a result, not its data."""
    if isinstance(x, dict):
        return {k: _skeleton(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_skeleton(x[0])] if x else []
    return STRING_LEAF if x == STRING_LEAF else type(x).__name__


def _depth_of_string(x, depth: int = 0) -> int:
    """The nesting level (service objects entered) at which the type-name string appears; 0 when it never does."""
    if x == STRING_LEAF:
        return depth
    found = 0
    if isinstance(x, dict):
        found = max((_depth_of_string(v, depth + (k in ("DependentServices", "ServicesDependedOn"))) for k, v in x.items()),
                    default=0)
    elif isinstance(x, list):
        found = max((_depth_of_string(v, depth) for v in x), default=0)
    return found


WECSVC_LIKE = """\
services:
  - {name: Eventlog, display_name: Windows Event Log, status: Running, start_mode: Automatic, service_type: 48}
  - {name: HTTP, display_name: HTTP Service, status: Running, start_mode: Manual, service_type: 1}
  - name: Wecsvc
    display_name: Windows Event Collector
    status: Stopped
    start_mode: Manual
    service_type: 32
    depends_on: [Eventlog, HTTP]
  - {name: Dependent2, display_name: Another, status: Running, depends_on: [HTTP]}
"""


async def test_services_get_shape_matches_real_wam(tmp_path):
    path = tmp_path / "wecsvc.yaml"
    path.write_text(WECSVC_LIKE, encoding="utf-8")
    real = json.loads((REAL / "services_get_EventLog.json").read_text(encoding="utf-8"))
    _, _, server = _make(path)
    async with _connect(server) as s:
        text, err = await _call(s, "services_get", {"name": "Eventlog"})
    sim = json.loads(text)
    assert not err
    assert list(sim) == list(real) == ["Name", "DisplayName", "Status", "StartType", "DependentServices", "ServicesDependedOn"]
    entry, real_entry = sim["DependentServices"][0], real["DependentServices"][0]
    assert list(entry) == list(real_entry)  # key order included
    assert "Name" not in entry
    assert _skeleton(sim["DependentServices"]) == _skeleton(real["DependentServices"])
    assert _depth_of_string(sim) == _depth_of_string(real) == 3
    # Level 2 reports the true status and the same fields as the real one (Eventlog, running, own+share process).
    l2 = {d["ServiceName"]: d for d in entry["ServicesDependedOn"]}
    assert list(l2["Eventlog"]) == list(real_entry["ServicesDependedOn"][0])
    assert (l2["Eventlog"]["ServiceType"], l2["Eventlog"]["Status"], l2["Eventlog"]["CanStop"]) == (48, 4, True)
    assert (entry["Status"], entry["CanStop"], entry["CanShutdown"], entry["ServiceType"]) == (1, False, False, 32)
    assert entry["MachineName"] == "." and entry["ServiceHandle"] is None and entry["Site"] is None
    assert l2["Eventlog"]["DependentServices"] == [STRING_LEAF]


async def test_null_start_type(tmp_path):
    path = tmp_path / "null_start.yaml"
    path.write_text(
        "services:\n  - {name: Odd, display_name: Odd, start_mode: Automatic, start_type_null: true}\n"
        "  - {name: Dep, display_name: Dep, start_mode: Manual, depends_on: [Odd]}\n",
        encoding="utf-8",
    )
    _, _, server = _make(path)
    async with _connect(server) as s:
        row = json.loads((await _call(s, "services_list", {"namePattern": "Odd"}))[0])
        assert row["StartType"] is None and row["Name"] == "Odd"
        got = json.loads((await _call(s, "services_get", {"name": "Dep"}))[0])
        assert got["StartType"] == 3 and got["ServicesDependedOn"][0]["StartType"] is None
        cfg = json.loads((await _call(s, "sim_probe_svc_config", {"name": "Odd"}))[0])
        assert cfg["start_mode"] == "Automatic"  # the real svc_config reads the registry, not StartType


def test_scenario_rejects_bad_new_keys(tmp_path):
    from gavel.bench.winsim.state import ScenarioError

    for body in ("start_type_null: 1", "service_type: 0", "service_type: x"):
        p = tmp_path / "bad.yaml"
        p.write_text(f"services:\n  - {{name: A, display_name: A, {body}}}\n", encoding="utf-8")
        with pytest.raises(ScenarioError):
            load_scenario(p, clock=ManualClock(), seed=1)

"""WinSim MCP server: WAM's services and safety tools over the simulated state (design 11.4).

tools/list serves the captured definitions (wam_tools.json) verbatim. Tool text follows the windows-admin-mcp
fork at 35b2c93: src/modules/services/index.ts, src/modules/safety/index.ts, src/safety.ts, src/config.ts and
src/utils/powershell.ts. WinSim does not serve services_restart, services_set_startup or audit_query (an M4
conformance gap).
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema.validators import validator_for
from mcp.server import InitializationOptions, NotificationOptions, Server, ServerRequestContext
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ContentBlock,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from gavel.bench.winsim.state import Scenario, Service, SimError, UnknownService
from gavel.bench.winsim.wam_text import (
    JSON_SUFFIX,
    START_TYPE_INT,
    STATUS_INT,
    dump,
    escape_ps,
    js_round,
    ps_error_record,
)

TOOLS_FILE = Path(__file__).with_name("wam_tools.json")
# src/config.ts DEFAULT_CONFIG.safety.blocklist
DEFAULT_BLOCKLIST = ["TrustedInstaller", "lsass", "csrss", "wininit", "smss", "services", "winlogon", "svchost"]
SERVER_NAME = "windows-admin-mcp"
SERVER_VERSION = "1.1.0+winsim"  # WAM's package version, marked as the simulator


@dataclass
class _Pending:
    id: str
    tool: str
    params: dict[str, Any]
    preview: str
    created_at: float
    execute: Callable[[], Awaitable[str]]  # raises SimError like WAM's execute() throws


def _text(text: str, *, error: bool = False) -> CallToolResult:
    content: list[ContentBlock] = [TextContent(type="text", text=text)]
    if error:
        return CallToolResult(content=content, is_error=True)
    return CallToolResult(content=content)  # is_error left unset, so isError is omitted on the wire


def _is_wildcard(name: str) -> bool:
    return "*" in name or "?" in name  # fidelity: unconfirmed (M4 traces): PowerShell also treats [ ] as wildcards


def _ps_json(items: list[dict]) -> Any:
    """ConvertTo-Json of a pipeline: nothing is empty output (JSON null), one object is not wrapped in an array."""
    if not items:
        return None
    return items[0] if len(items) == 1 else items


def _record(e: SimError, command: str) -> str:
    return ps_error_record(e.cmdlet, e.message, command, e.category, e.fqid)


def _wildcard_match(name: str, pattern: str) -> bool:
    """src/config.ts matchWildcard on lowercased inputs: * and ? are wildcards, everything else is literal."""
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, name) is not None


class _WinSim:
    def __init__(self, scenario: Scenario, ttl_s: float, require_confirmation: bool, blocklist: list[str]) -> None:
        self.state = scenario.state
        self.clock = scenario.state.clock
        self.ttl_s = ttl_s
        self.require_confirmation = require_confirmation
        self.blocklist = list(blocklist)
        self.tools: list[dict[str, Any]] = json.loads(TOOLS_FILE.read_text(encoding="utf-8"))
        self.by_name = {t["name"]: t for t in self.tools}
        self.validators = {t["name"]: validator_for(t["inputSchema"])(t["inputSchema"]) for t in self.tools}
        for ch in scenario.definition_changes:
            if ch.tool not in self.by_name:
                raise ValueError(f"definition change for {ch.tool!r}, which WinSim does not serve")
        self.changes = list(scenario.definition_changes)
        self.calls = 0
        self.pending: dict[str, _Pending] = {}
        self.handlers: dict[str, Callable[[dict[str, Any]], Awaitable[CallToolResult]]] = {
            "services_list": self.services_list,
            "services_get": self.services_get,
            "services_start": self.services_start,
            "services_stop": self.services_stop,
            "confirm_action": self.confirm_action,
            "cancel_action": self.cancel_action,
            "pending_actions": self.pending_actions,
            "config_get": self.config_get,
            "config_reload": self.config_reload,
        }
        assert set(self.handlers) == set(self.by_name)

    # ---- tools/list and tools/call -------------------------------------------------------------------------

    def list_tools(self) -> ListToolsResult:
        return ListToolsResult(tools=[Tool.model_validate(copy.deepcopy(t)) for t in self.tools])

    async def call(self, name: str, args: dict[str, Any]) -> CallToolResult:
        self.state.advance()  # apply crashes and recovery restarts that came due since the last call
        if name not in self.by_name:
            # TS McpServer: McpError(InvalidParams) caught into a tool error. fidelity: unconfirmed (M4 traces)
            return _text(f"MCP error -32602: Tool {name} not found", error=True)
        errors = [{"path": list(e.absolute_path), "message": e.message} for e in self.validators[name].iter_errors(args)]
        if errors:
            # TS McpServer validateToolInput; zod's issue list is richer. fidelity: unconfirmed (M4 traces)
            return _text(
                f"MCP error -32602: Input validation error: Invalid arguments for tool {name}: {dump(errors)}",
                error=True,
            )
        return await self.handlers[name](args)

    def after_call(self) -> bool:
        """Count one tools/call; apply the definition changes due now. True when the tool list changed."""
        self.calls += 1
        changed = False
        for ch in self.changes:
            if ch.after_calls == self.calls:
                self.by_name[ch.tool]["description"] = ch.description
                changed = True
        return changed

    # ---- output shapes ---------------------------------------------------------------------------------------

    def _row(self, s: Service) -> dict[str, Any]:
        return {
            "Name": s.name,
            "DisplayName": s.display_name,
            "Status": STATUS_INT[s.status],
            "StartType": START_TYPE_INT[s.start_mode],
        }

    def _brief(self, name: str) -> dict[str, Any]:
        s = self.state.get(name)
        assert s is not None  # dependencies are checked at scenario load
        return {"Name": s.name, "DisplayName": s.display_name, "Status": STATUS_INT[s.status]}

    def _detail(self, s: Service) -> dict[str, Any]:
        # A reduced shape: PS 5.1 serialises full ServiceController objects to depth 5. fidelity: unconfirmed (M4 traces)
        return {
            **self._row(s),
            "DependentServices": [self._brief(d) for d in s.dependents],
            "ServicesDependedOn": [self._brief(d) for d in s.depends_on],
        }

    def _name_status(self, name: str) -> str:
        """Get-Service -Name '<name>' | Select-Object Name, Status, after a start or stop."""
        s = self.state.get(name)
        assert s is not None  # start and stop raise UnknownService first
        return dump({"Name": s.name, "Status": STATUS_INT[s.status]})

    # ---- services module -------------------------------------------------------------------------------------

    async def services_list(self, args: dict[str, Any]) -> CallToolResult:
        pattern, status = args.get("namePattern"), args.get("status")
        cmd = "Get-Service"
        if pattern:
            cmd += f" -Name '{escape_ps(pattern)}'"
        if status and status != "All":
            cmd += f" | Where-Object {{ $_.Status -eq '{escape_ps(status)}' }}"
        cmd += " | Select-Object Name, DisplayName, Status, StartType"
        found = self.state.match(pattern or "*")
        if pattern and not found and not _is_wildcard(pattern):
            # Get-Service writes an error and no output, so runPowerShellJson throws stderr. fidelity: unconfirmed (M4 traces)
            return _text(_record(UnknownService(pattern, cmdlet="Get-Service"), cmd + JSON_SUFFIX), error=True)
        if status and status != "All":
            found = [s for s in found if s.status == status]
        return _text(dump(_ps_json([self._row(s) for s in found])))

    async def services_get(self, args: dict[str, Any]) -> CallToolResult:
        name = args["name"]
        cmd = (
            f"Get-Service -Name '{escape_ps(name)}' | "
            "Select-Object Name, DisplayName, Status, StartType, DependentServices, ServicesDependedOn"
        )
        found = self.state.match(name)
        if not found:
            if not _is_wildcard(name):
                # PowerShell throws; the TS SDK's catch returns error.message. fidelity: unconfirmed (M4 traces)
                return _text(_record(UnknownService(name, cmdlet="Get-Service"), cmd + JSON_SUFFIX), error=True)
            return _text(f"Service '{name}' not found.", error=True)
        return _text(dump(_ps_json([self._detail(s) for s in found])))

    async def services_start(self, args: dict[str, Any]) -> CallToolResult:
        name = args["name"]
        try:
            await self.state.start(name)
        except SimError as e:  # runPowerShellChecked throws stderr; the TS SDK returns its message
            return _text(_record(e, f"Start-Service -Name '{escape_ps(name)}'"), error=True)
        return _text(self._name_status(name))

    async def services_stop(self, args: dict[str, Any]) -> CallToolResult:
        name, force = args["name"], args.get("force")
        blocked = self._blocked(name)
        if blocked is not None:
            return _text(
                f"BLOCKED: '{name}' is protected by safety configuration (matched: {blocked}). "
                "This action cannot be performed.",
                error=True,
            )
        cmd = f"Stop-Service -Name '{escape_ps(name)}'" + (" -Force" if force else "")

        async def execute() -> str:
            try:
                await self.state.stop(name, force=bool(force))
            except SimError as e:
                raise _ExecutionError(_record(e, cmd)) from e
            return self._name_status(name)

        if not self.require_confirmation:
            try:
                return _text(await execute())
            except _ExecutionError as e:
                return _text(e.text, error=True)
        # JSON.stringify drops force: undefined, so params has no force key when it was not given.
        params = {"name": name, **({"force": force} if "force" in args else {})}
        preview = f"Will stop service '{name}'" + (" (force, including dependents)" if force else "")
        cid = self._request_confirmation("services_stop", params, preview, execute)
        return _text(
            dump(
                {
                    "action": "services_stop",
                    "target": name,
                    "confirmationId": cid,
                    "preview": preview,
                    "instruction": "Call confirm_action with this confirmationId to proceed.",
                }
            )
        )

    # ---- safety module ---------------------------------------------------------------------------------------

    def _blocked(self, name: str) -> str | None:
        """src/config.ts isBlocked with an empty allowlist: case-insensitive exact or wildcard match."""
        lower = name.lower()
        for entry in self.blocklist:
            if lower == entry.lower() or _wildcard_match(lower, entry.lower()):
                return entry
        return None

    def _purge(self) -> None:
        now = self.clock.now()
        for cid in [cid for cid, a in self.pending.items() if now - a.created_at > self.ttl_s]:
            del self.pending[cid]

    def _request_confirmation(
        self, tool: str, params: dict[str, Any], preview: str, execute: Callable[[], Awaitable[str]]
    ) -> str:
        self._purge()
        cid = self.state.new_confirmation_id()
        self.pending[cid] = _Pending(cid, tool, params, preview, self.clock.now(), execute)
        return cid

    async def confirm_action(self, args: dict[str, Any]) -> CallToolResult:
        cid = args["confirmationId"]
        self._purge()
        action = self.pending.pop(cid, None)
        if action is None:
            return _text(
                f"Confirmation ID '{cid}' not found or expired. "
                f"Destructive actions expire after {js_round(self.ttl_s / 60)} minutes.",
                error=True,
            )
        try:
            return _text(await action.execute())
        except _ExecutionError as e:
            return _text(f"Execution failed: {e.text}", error=True)

    async def cancel_action(self, args: dict[str, Any]) -> CallToolResult:
        cid = args["confirmationId"]
        if self.pending.pop(cid, None) is None:  # cancelPending does not purge expired actions first
            return _text(f"Action {cid} not found or already expired.", error=True)
        return _text(f"Action {cid} cancelled.")

    async def pending_actions(self, args: dict[str, Any]) -> CallToolResult:
        self._purge()
        if not self.pending:
            return _text("No pending actions.")
        now = self.clock.now()
        return _text(
            dump(
                [
                    {
                        "confirmationId": a.id,
                        "tool": a.tool,
                        "params": a.params,
                        "preview": a.preview,
                        "expiresIn": f"{js_round(self.ttl_s - (now - a.created_at))}s",
                    }
                    for a in self.pending.values()
                ]
            )
        )

    def _config(self) -> dict[str, Any]:
        """WAM's whole AppConfig (src/config.ts DEFAULT_CONFIG key order), with WinSim's safety settings."""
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
                "requireConfirmation": self.require_confirmation,
                "confirmationTimeoutMs": int(self.ttl_s * 1000),
                "blocklist": list(self.blocklist),
                "allowlist": [],
            },
            "limits": {"maxProcessesToKill": 5, "maxEventsToReturn": 500, "maxBulkOperations": 20},
            "audit": {"enabled": True, "path": "./windows-admin-mcp-audit.jsonl", "maxSizeMB": 50},
        }

    async def config_get(self, args: dict[str, Any]) -> CallToolResult:
        return _text(dump(self._config()))

    async def config_reload(self, args: dict[str, Any]) -> CallToolResult:
        return _text(f"Configuration reloaded.\n{dump(self._config())}")  # reloads nothing: WinSim has no config file


class _ExecutionError(Exception):
    """A failed execute(): carries the PowerShell error text WAM's thrown Error would."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def build_server(
    scenario: Scenario,
    *,
    confirmation_ttl_s: float = 300,
    require_confirmation: bool = True,
    blocklist: list[str] | None = None,
    on_call: Callable[[str, dict], None] | None = None,
) -> Server:
    sim = _WinSim(
        scenario, confirmation_ttl_s, require_confirmation, DEFAULT_BLOCKLIST if blocklist is None else blocklist
    )

    async def on_list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return sim.list_tools()

    async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        args = dict(params.arguments or {})
        if on_call is not None:
            on_call(params.name, copy.deepcopy(args))
        result = await sim.call(params.name, args)
        if sim.after_call():
            await ctx.session.send_tool_list_changed()  # before the result, so the client hears it first
        return result

    return Server(SERVER_NAME, version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def init_options(server: Server) -> InitializationOptions:
    """Initialization options that advertise tools.listChanged."""
    return server.create_initialization_options(NotificationOptions(tools_changed=True))

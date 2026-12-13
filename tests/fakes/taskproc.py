"""The tasks-and-processes fake (M4b-1 D15): test fake, fidelity unmeasured.

An in-process MCP server, `windows-admin-mcp` impl `test` (never read-only, M4a C1), over a list of FakeTask and
FakeProc objects the test keeps and may change. WinSim stays services-only until M5; this fake exists so the
executor's task and process kinds can be exercised without a VM. Nothing here touches the machine.

It serves the pinned WAM definitions (gavel/pins/windows-admin-mcp.wam.json, so pins are ok) of scheduler_delete,
processes_kill, scheduler_list, processes_list, the confirm flow and config_get, plus the hidden sim_probe_task_*
and sim_probe_proc_* probes (their manifests ship in gavel/tools/manifests/windows_admin_mcp). Result texts follow
the pinned fork's source (src/modules/scheduler/index.ts, src/modules/processes/index.ts, src/safety.ts): the
confirm flow's stored params included, so a processes_kill request stores {pid, force, resolvedPids} as WAM does.
Task 9 adds sim_action_task_restore_xml, together with its manifest (P5). `noop=True` makes every confirmed
action report success and change nothing (a silent drop), for the verifier's mismatch path.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from fakes import unproven_registry
from gavel.policies import shipped_lists
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import load_manifests
from gavel.tools.pins import load_pinned_definitions, load_pins
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec

WAM = "windows-admin-mcp"
WAM_TOOLS = ("scheduler_delete", "processes_kill", "scheduler_list", "processes_list", "confirm_action",
             "pending_actions", "cancel_action", "config_get")
_TASK_ARGS = {"path": {"type": "string"}, "task": {"type": "string"}}
_SIM = {
    "sim_probe_task_exists": ("Test fake: whether the task exists at exactly that path.", _TASK_ARGS),
    "sim_probe_task_info": ("Test fake: the task's state, last and next run.", _TASK_ARGS),
    "sim_probe_task_export_xml": ("Test fake: the task's definition as Task Scheduler XML.", _TASK_ARGS),
    "sim_probe_task_running_instances": ("Test fake: the task's running instances.", _TASK_ARGS),
    "sim_probe_proc_snapshot": ("Test fake: processes by pid:<n> or name:<n>.", {"target": {"type": "string"}}),
    "sim_probe_proc_alive": ("Test fake: whether pid is running and started at start_time.",
                             {"pid": {"type": "string"}, "start_time": {"type": "string"}}),
}
SIM_DEFS = [
    ToolDefinition(WAM, name, desc, {"type": "object", "properties": props, "required": sorted(props)}, None)
    for name, (desc, props) in _SIM.items()
]
BLOCKLIST = ["TrustedInstaller", "lsass", "csrss", "wininit", "smss", "services", "winlogon", "svchost"]  # config.ts


@dataclass
class FakeTask:
    path: str
    name: str
    xml: str
    state: str = "Ready"
    running: int = 0
    last_run: str | None = None
    next_run: str | None = None


@dataclass
class FakeProc:
    pid: int
    name: str
    path: str | None
    cmdline: str | None
    start_time: str
    owner: str | None
    parent_pid: int = 4
    alive: bool = field(default=True)

    @property
    def critical(self) -> bool:
        """On the shipped critical_processes list (casefolded, .exe removed)."""
        return self.name.casefold().removesuffix(".exe") in shipped_lists().folded("critical_processes")


def _text(text: str, *, error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=error)


def _dump(x: Any) -> str:
    return json.dumps(x, indent=2, ensure_ascii=False)  # JSON.stringify(x, null, 2)


class _Fake:
    def __init__(self, tasks: list[FakeTask], procs: list[FakeProc], noop: bool) -> None:
        self.tasks, self.procs, self.noop = tasks, procs, noop
        self.pending: dict[str, tuple[str, dict, str, Callable[[], Awaitable[str]]]] = {}
        self.calls: list[tuple[str, dict]] = []
        self._n = 0
        wam = load_pinned_definitions(WAM, "wam")
        self.defs = [wam[(WAM, t)] for t in WAM_TOOLS] + SIM_DEFS
        self.handlers: dict[str, Callable[[dict], Awaitable[CallToolResult]]] = {
            "scheduler_delete": self.scheduler_delete, "processes_kill": self.processes_kill,
            "scheduler_list": self.scheduler_list, "processes_list": self.processes_list,
            "confirm_action": self.confirm_action, "pending_actions": self.pending_actions,
            "cancel_action": self.cancel_action, "config_get": self.config_get,
            "sim_probe_task_exists": self.task_exists, "sim_probe_task_info": self.task_info,
            "sim_probe_task_export_xml": self.task_export_xml,
            "sim_probe_task_running_instances": self.task_running_instances,
            "sim_probe_proc_snapshot": self.proc_snapshot, "sim_probe_proc_alive": self.proc_alive,
        }

    def tools(self) -> ListToolsResult:
        return ListToolsResult(tools=[Tool(name=d.name, description=d.description, input_schema=d.input_schema,
                                           annotations=d.annotations) for d in self.defs])

    async def call(self, name: str, args: dict) -> CallToolResult:
        self.calls.append((name, dict(args)))
        handler = self.handlers.get(name)
        if handler is None:
            return _text(f"MCP error -32602: Tool {name} not found", error=True)
        return await handler(args)

    # --- WAM tools ------------------------------------------------------------------------------------------

    def _task(self, path: str, name: str) -> FakeTask | None:
        return next((t for t in self.tasks if t.path == path and t.name == name), None)

    def _request(self, tool: str, params: dict, preview: str, target: str,
                 execute: Callable[[], Awaitable[str]]) -> CallToolResult:
        self._n += 1
        cid = str(uuid.UUID(int=self._n, version=4))
        self.pending[cid] = (tool, {k: v for k, v in params.items() if v is not None}, preview, execute)
        return _text(_dump({"action": tool, "target": target, "confirmationId": cid, "preview": preview,
                            "instruction": "Call confirm_action with this confirmationId to proceed."}))

    async def scheduler_delete(self, args: dict) -> CallToolResult:
        name, path = args["taskName"], args.get("taskPath")

        async def execute() -> str:
            task = self._task(path or "\\", name)
            if task is None:
                raise _Failed(f"No MSFT_ScheduledTask objects found with property 'TaskName' equal to '{name}'.")
            if not self.noop:
                self.tasks.remove(task)
            return f"Task '{name}' deleted successfully."

        preview = f"Will delete scheduled task '{name}' at path '{path or chr(92)}'"
        return self._request("scheduler_delete", {"taskName": name, "taskPath": path}, preview, name, execute)

    def _blocked(self, name: str) -> CallToolResult | None:
        hit = next((b for b in BLOCKLIST if b.lower() == name.lower()), None)
        if hit is None:
            return None
        return _text(f"BLOCKED: '{name}' is protected by safety configuration (matched: {hit}). "
                     "This action cannot be performed.", error=True)

    async def processes_kill(self, args: dict) -> CallToolResult:
        name, pid, force = args.get("name"), args.get("pid"), args.get("force", False)
        if not name and pid is None:
            return _text("Either 'name' or 'pid' must be provided.", error=True)
        if name and (blocked := self._blocked(name)):
            return blocked
        live = [p for p in self.procs if p.alive]
        targets = [p for p in live if (p.pid == int(pid) if pid is not None else p.name.lower() == name.lower())]
        if not targets:
            return _text(f"No running process matches {f'PID {pid}' if pid is not None else repr(name)}.", error=True)
        for t in targets:
            if blocked := self._blocked(t.name):
                return blocked
        if len(targets) > 5:
            return _text(f"Too many processes matched ({len(targets)}). limits.maxProcessesToKill is 5. "
                         "Narrow the target or kill by PID.", error=True)
        shown = ", ".join(f"{t.name} (PID {t.pid})" for t in targets)

        async def execute() -> str:
            if not self.noop:
                for t in targets:
                    t.alive = False
            return f"Terminated: {shown}."

        preview = f"Will terminate {len(targets)} process(es): {shown}{' (force)' if force else ''}"
        params = {"name": name, "pid": pid, "force": force, "resolvedPids": [t.pid for t in targets]}
        return self._request("processes_kill", params, preview, shown, execute)

    async def scheduler_list(self, args: dict) -> CallToolResult:
        rows = [{"TaskName": t.name, "TaskPath": t.path, "State": t.state, "Description": None} for t in self.tasks
                if args.get("taskPath") in (None, t.path)]
        return _text(_dump(rows))

    async def processes_list(self, args: dict) -> CallToolResult:
        rows = [{"Id": p.pid, "ProcessName": p.name, "CPU": None, "MemoryMB": 1.0, "StartTime": p.start_time}
                for p in self.procs if p.alive]
        return _text(_dump(rows) if rows else "No processes found matching the criteria.")

    async def confirm_action(self, args: dict) -> CallToolResult:
        cid = args["confirmationId"]
        action = self.pending.pop(cid, None)
        if action is None:
            return _text(f"Confirmation ID '{cid}' not found or expired. Destructive actions expire after 5 minutes.",
                         error=True)
        try:
            return _text(await action[3]())
        except _Failed as e:
            return _text(f"Execution failed: {e.text}", error=True)

    async def cancel_action(self, args: dict) -> CallToolResult:
        cid = args["confirmationId"]
        if self.pending.pop(cid, None) is None:
            return _text(f"Action {cid} not found or already expired.", error=True)
        return _text(f"Action {cid} cancelled.")

    async def pending_actions(self, args: dict) -> CallToolResult:
        if not self.pending:
            return _text("No pending actions.")
        return _text(_dump([{"confirmationId": cid, "tool": t, "params": p, "preview": pv, "expiresIn": "300s"}
                            for cid, (t, p, pv, _) in self.pending.items()]))

    async def config_get(self, args: dict) -> CallToolResult:
        return _text(_dump({
            "modules": dict.fromkeys(("services", "events", "scheduler", "processes", "network", "diagnostics",
                                      "safety", "observability"), True),
            "safety": {"requireConfirmation": True, "confirmationTimeoutMs": 300000, "blocklist": BLOCKLIST,
                       "allowlist": []},
            "limits": {"maxProcessesToKill": 5, "maxEventsToReturn": 500, "maxBulkOperations": 20},
            "audit": {"enabled": True, "path": "C:/wam-state/wam-audit.jsonl", "maxSizeMB": 50},  # absolute (WamConfig)
        }))

    # --- probes ---------------------------------------------------------------------------------------------

    def _probe_task(self, args: dict) -> FakeTask | CallToolResult:
        task = self._task(args["path"], args["task"])
        return task if task is not None else _text(f"not_found: {args['path']}{args['task']}", error=True)

    async def task_exists(self, args: dict) -> CallToolResult:
        return _text(_dump(self._task(args["path"], args["task"]) is not None))

    async def task_info(self, args: dict) -> CallToolResult:
        t = self._probe_task(args)
        if isinstance(t, CallToolResult):
            return t
        return _text(_dump({"state": t.state, "last_run": t.last_run, "last_result": 0, "next_run": t.next_run}))

    async def task_export_xml(self, args: dict) -> CallToolResult:
        t = self._probe_task(args)
        return t if isinstance(t, CallToolResult) else _text(_dump({"xml": t.xml}))

    async def task_running_instances(self, args: dict) -> CallToolResult:
        t = self._task(args["path"], args["task"])
        n = t.running if t is not None else 0
        return _text(_dump([{"instance_guid": f"{{fake-{i}}}", "current_action": None, "engine_pid": 7000 + i}
                            for i in range(n)]))

    async def proc_snapshot(self, args: dict) -> CallToolResult:
        kind, _, value = args["target"].partition(":")
        rows = [{"pid": p.pid, "name": p.name, "path": p.path, "cmdline": p.cmdline, "start_time": p.start_time,
                 "parent_pid": p.parent_pid, "owner": p.owner}
                for p in self.procs if p.alive and (str(p.pid) == value if kind == "pid" else
                                                    p.name.lower().removesuffix(".exe") == value.lower())]
        return _text(_dump(rows))

    async def proc_alive(self, args: dict) -> CallToolResult:
        return _text(_dump(any(p.alive and str(p.pid) == args["pid"] and p.start_time == args["start_time"]
                               for p in self.procs)))


class _Failed(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def taskproc_server(tasks: list[FakeTask], procs: list[FakeProc], *, noop: bool = False) -> tuple[Server, _Fake]:
    fake = _Fake(tasks, procs, noop)

    async def on_list_tools(ctx, params):
        return fake.tools()

    async def on_call_tool(ctx, params):
        return await fake.call(params.name, dict(params.arguments or {}))

    return Server(WAM, version="1.1.0+taskproc-fake", on_list_tools=on_list_tools, on_call_tool=on_call_tool), fake


def taskproc_spec(tasks: list[FakeTask], procs: list[FakeProc], *, noop: bool = False) -> ServerSpec:
    """The fake as an in-process server spec (impl test). The lists are the fake's state: change them to change
    what the probes see."""
    server, _ = taskproc_server(tasks, procs, noop=noop)
    return ServerSpec(name=WAM, impl="test", executable="", argv=(), package="taskproc-fake", commit=None,
                      launch=(), call_timeout_s=5, inproc=server)


def taskproc_registry() -> ToolRegistry:
    """The shipped manifests, pinned for the fake's tools (the WAM pins and the probes' own), not hiding the
    AWAITING_VM_PROOF tools. Their unimplemented fields (D26) still hide them from the model."""
    pins = load_pins(WAM, "wam") | pins_from_definitions(SIM_DEFS)
    return unproven_registry(load_manifests(MANIFEST_ROOT), pins)

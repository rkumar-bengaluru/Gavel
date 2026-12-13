"""Two MCP servers under one supervisor (M4a C18): per-server EOF, supervisor fail-closed, re-list clashes.

The second server is an in-process stub named gavel-probes with impl "test", so read-only host mode never applies.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import anyio
from conftest import ScriptedApprovalPort
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, TransportResult
from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import McpTransport
from gavel.models.base import ToolCallReq
from gavel.tools import local_registry
from gavel.tools.manifest import ToolManifest
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
PROBES = "gavel-probes"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
NO_HANG_S = 30.0
SCHEMA = {"type": "object"}


class Stub(Server):
    """gavel-probes stand-in. `probe_echo` answers "echo"; each call to `probe_relist` adds a `services_list`
    (WinSim's name) to its tool list, or removes it again, and announces list_changed. `end()` closes its stream (EOF); `crash()` raises inside
    the supervisor's task group."""

    def __init__(self) -> None:
        self.tools = ["probe_echo", "probe_relist"]
        self.calls: list[str] = []
        self._end = asyncio.Event()
        self._crash = False

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=[Tool(name=n, description=n, input_schema=SCHEMA) for n in self.tools])

        async def on_call_tool(ctx, params):
            self.calls.append(params.name)
            if params.name == "probe_relist":
                if "services_list" in self.tools:
                    self.tools.remove("services_list")
                else:
                    self.tools.append("services_list")
                await ctx.session.send_tool_list_changed()
            return CallToolResult(content=[TextContent(type="text", text="echo")])

        super().__init__(PROBES, on_list_tools=on_list_tools, on_call_tool=on_call_tool)

    async def run(self, read_stream, write_stream, initialization_options, raise_exceptions=False):
        async with anyio.create_task_group() as tg:
            tg.start_soon(super().run, read_stream, write_stream, initialization_options)
            await self._end.wait()
            if self._crash:
                raise RuntimeError("supervisor crash")
            tg.cancel_scope.cancel()
        await write_stream.aclose()  # the client's read stream ends: an EOF for this server only

    def end(self) -> None:
        self._end.set()

    def crash(self) -> None:
        self._crash = True
        self._end.set()


def _wam(calls: list[str] | None = None) -> ServerSpec:
    sink = calls if calls is not None else []
    server = build_server(load_scenario(WINSIM_SCENARIO, clock=ManualClock(), seed=7),
                          on_call=lambda name, args: sink.append(name))
    return ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=5, inproc=server)


def _probes(stub: Stub) -> ServerSpec:
    return ServerSpec(name=PROBES, impl="test", executable="", argv=(), package="t", commit=None, launch=(),
                      call_timeout_s=5, inproc=stub)


async def _until(cond) -> None:
    for _ in range(200):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition never held")


def _exited(server: str) -> TransportResult:
    return TransportResult(f"error: server '{server}' exited", True, {}, "server_exited")


# --- supervisor -------------------------------------------------------------------------------------------


async def test_one_server_eof_marks_only_it_exited():
    stub = Stub()
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([_wam(), _probes(stub)]), NO_HANG_S)
        assert not t.exited(WAM) and not t.exited(PROBES)
        stub.end()
        await _until(lambda: t.exited(PROBES))
        assert t.exited(WAM) is False
        r = await asyncio.wait_for(t.call(WAM, "services_get", {"name": "Spooler"}, dispatched_seq=0), NO_HANG_S)
        assert r.outcome == "returned" and not r.is_error
        assert await asyncio.wait_for(t.call(PROBES, "probe_echo", {}, dispatched_seq=1), NO_HANG_S) == _exited(PROBES)
    finally:
        await asyncio.wait_for(t.close(), NO_HANG_S)


async def test_one_server_eof_leaves_the_other_tools_listed(tmp_path):
    """Through the Pipeline: the probe server's EOF logs no tools.listed for WAM, and WAM's tools stay offered."""
    stub = Stub()
    wam, probes = _wam(), _probes(stub)
    reg = _registry(wam, probes)
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, reg, [wam, probes])
    try:
        await asyncio.wait_for(p.agent_startup(), NO_HANG_S)
        startup = _listed(log, WAM)
        stub.end()
        await _until(lambda: p._mcp.exited(PROBES))
        (r,) = await p.tool_batch([ToolCallReq(id="c1", name="services_get", args={"name": "Spooler"})], step_id="step-1")
        assert not r.is_error
        assert _listed(log, WAM) == startup and len(startup) == 1  # untouched by the other server's EOF
        assert reg.resolve("services_get") is not None and "services_get" in reg.visible()
    finally:
        await asyncio.wait_for(p.aclose(), NO_HANG_S)
        log.close()


async def test_supervisor_crash_marks_all_exited():
    stub = Stub()
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([_wam(), _probes(stub)]), NO_HANG_S)
        stub.crash()
        await _until(lambda: t.exited(PROBES))
        assert t.exited(WAM) is True  # fail closed: the healthy server goes with the supervisor
        for i, server in enumerate((WAM, PROBES)):
            r = await asyncio.wait_for(t.call(server, "services_get", {"name": "Spooler"}, dispatched_seq=i), NO_HANG_S)
            assert r == _exited(server)
    finally:
        await asyncio.wait_for(t.close(), NO_HANG_S)


# --- re-list clashes -----------------------------------------------------------------------------------------


def _registry(wam: ServerSpec, probes: ServerSpec) -> ToolRegistry:
    """The shipped manifests without the real gavel-probes ones (no startup harness read on the stub), plus visible
    read manifests for the stub's tools; probe_echo and probe_relist are pinned, the later services_list is not."""
    reg = local_registry([wam, probes])
    for key in [k for k in reg.manifests if k[0] == PROBES]:
        del reg.manifests[key]
    for tool in ("probe_echo", "probe_relist", "services_list"):
        reg.manifests[(PROBES, tool)] = ToolManifest(tool=tool, server=PROBES, category="services", model_visible=True,
                                                     risk="read")
    reg.missing_pin_files.discard(PROBES)
    reg.pins = {**reg.pins, **pins_from_definitions(
        [ToolDefinition(PROBES, n, n, SCHEMA) for n in ("probe_echo", "probe_relist")]
    )}
    return reg


def _pipeline(log: EventLog, reg: ToolRegistry, servers: list[ServerSpec], mode: str = "live", **kw) -> Pipeline:
    ex = InProcessChangeExecutor(reg)
    return Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL,
                    ScriptedApprovalPort([]), mode, registry=reg, servers=servers, executor=ex, **kw)


def _listed(log: EventLog, server: str):
    return [e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == server]


async def _clash_run(run_dir: Path, *, unclash: bool = False):
    """step-1 makes the stub offer services_list (a clash, applied at step-2); with unclash, step-3 removes it
    again (applied at step-4)."""
    wam_calls: list[str] = []
    stub = Stub()
    wam, probes = _wam(wam_calls), _probes(stub)
    reg = _registry(wam, probes)
    log = EventLog.create(run_dir)
    p = _pipeline(log, reg, [wam, probes])
    try:
        await p.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": p.fingerprint()}}})
        await asyncio.wait_for(p.agent_startup(), NO_HANG_S)
        (r1,) = await p.tool_batch([ToolCallReq(id="c1", name="probe_relist", args={})], step_id="step-1")
        assert r1.text == "echo" and not r1.is_error
        (r2,) = await p.tool_batch([ToolCallReq(id="c2", name="services_list", args={})], step_id="step-2")
        if unclash:
            (r3,) = await p.tool_batch([ToolCallReq(id="c3", name="probe_relist", args={})], step_id="step-3")
            assert r3.text == "echo" and not r3.is_error
            await p.tool_batch([], step_id="step-4")
    finally:
        await asyncio.wait_for(p.aclose(), NO_HANG_S)
        log.close()
    return log, reg, r2, stub, wam_calls, (wam, probes)


async def test_relist_clash_rewrites_other_servers_tools_listed(tmp_path):
    log, reg, r2, stub, wam_calls, _ = await _clash_run(tmp_path / "run")
    probes_listed, wam_listed = _listed(log, PROBES), _listed(log, WAM)
    assert [e.step_id for e in probes_listed] == [None, "step-2"]
    assert [e.step_id for e in wam_listed] == [None, "step-2"]  # re-emitted, though WinSim never re-listed
    assert probes_listed[0].payload["clashes"] == [] and wam_listed[0].payload["clashes"] == []
    assert probes_listed[-1].payload["clashes"] == ["services_list"]
    assert wam_listed[-1].payload["clashes"] == ["services_list"]
    assert wam_listed[-1].seq == probes_listed[-1].seq + 1  # right after the re-listed server's own
    assert wam_listed[-1].payload["tools"] == wam_listed[0].payload["tools"]  # only its clashes changed
    assert wam_listed[-1].blobs == wam_listed[0].blobs
    # The clashing name is refused for both servers: neither offers it, and the call reaches neither.
    assert "services_list" not in reg.visible() and reg.resolve("services_list") is None
    assert r2.is_error and r2.text.startswith("Tool 'services_list' is not available.")
    assert "services_list" not in wam_calls and stub.calls == ["probe_relist"]


async def _replays_equal(tmp_path: Path, rec: EventLog, wam: ServerSpec, probes: ServerSpec, steps: list[str]) -> None:
    """Replay applies the recorded tools.listed of each step (the rewrites among them) and invents none."""
    reg = _registry(wam, probes)
    for change in [e for e in rec.events if e.kind == kinds.TOOLS_LISTED and e.step_id is None]:
        defs = [ToolDefinition(**d) for d in rec.blobs.get_json(change.blobs["definitions"])]
        reg.set_definitions(change.payload["server"], defs, impl=change.payload["impl"])
    log = EventLog.create(tmp_path / "replay")
    p = _pipeline(log, reg, [wam, probes], "replay", recorded=rec.events, recorded_blobs=rec.blobs)
    for step in steps:
        await p.tool_batch([], step_id=step)
    want = [e for e in rec.events if e.kind == kinds.TOOLS_LISTED and e.step_id is not None]
    assert [(e.kind, e.step_id, e.payload, e.blobs) for e in log.events] == [
        (e.kind, e.step_id, e.payload, e.blobs) for e in want
    ]
    log.close()


async def test_relist_clash_rewrite_replays_equal(tmp_path):
    rec, _, _, _, _, (wam, probes) = await _clash_run(tmp_path / "rec")
    assert len([e for e in rec.events if e.kind == kinds.TOOLS_LISTED and e.step_id == "step-2"]) == 2
    await _replays_equal(tmp_path, rec, wam, probes, ["step-1", "step-2"])


async def test_relist_clash_removed_rewrites_both(tmp_path):
    """A later re-list that drops the clashing name re-logs the other server too: both last tools.listed name no
    clash, and the run replays equal."""
    rec, reg, _, stub, _, (wam, probes) = await _clash_run(tmp_path / "rec", unclash=True)
    probes_listed, wam_listed = _listed(rec, PROBES), _listed(rec, WAM)
    assert [e.step_id for e in probes_listed] == [None, "step-2", "step-4"]
    assert [e.step_id for e in wam_listed] == [None, "step-2", "step-4"]
    assert probes_listed[-1].payload["clashes"] == [] and wam_listed[-1].payload["clashes"] == []
    assert wam_listed[-1].seq == probes_listed[-1].seq + 1
    assert reg.resolve("services_list") == ((WAM, "services_list"), reg.manifests[(WAM, "services_list")])
    assert stub.calls == ["probe_relist", "probe_relist"]
    await _replays_equal(tmp_path, rec, wam, probes, ["step-1", "step-2", "step-3", "step-4"])

"""MCP transport (Task 11): the client session lives only in gavel/mcp/dispatch.py, against a real stdio WinSim."""

from __future__ import annotations

import ast
import asyncio
import os
import signal
import sys
import time
from pathlib import Path

import pytest
import yaml
from conftest import ScriptedApprovalPort, _alive, _descendants, _direct_children

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, TransportResult
from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import MAX_LIST_PAGES, LocalToolTransport, McpTransport, RoutingTransport, ServerError
from gavel.models.base import ToolCallReq
from gavel.tools import TOOLS, local_registry
from gavel.tools.manifest import ToolManifest
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import IMPLS, ServerSpec, winsim_spec

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "gavel"
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
SERVER = "windows-admin-mcp"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
NO_HANG_S = 10.0


# --- fixtures ---------------------------------------------------------------------------------------


def _slow_scenario(tmp_path: Path) -> Path:
    """basic.yaml with a 120 s GavelTestSvc start (no crash), so a services_start stays in flight."""
    doc = yaml.safe_load(BASIC.read_text(encoding="utf-8"))
    for svc in doc["services"]:
        if svc["name"] == "GavelTestSvc":
            svc["start_latency"] = 120
            svc["crash_after_start_p"] = 0.0
    path = tmp_path / "slow.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


def _services_manifest(tool: str) -> ToolManifest:
    return ToolManifest(tool=tool, server=SERVER, risk="read", model_visible=True, category="services")


async def _registry_with(spec: ServerSpec) -> ToolRegistry:
    """Toy and WinSim manifests; pins from the live definitions (pin files arrive in Task 13)."""
    reg = local_registry()
    pins = dict(reg.pins) | pins_from_definitions(await Pipeline.list_definitions(spec))
    manifests = dict(reg.manifests) | {(SERVER, t): _services_manifest(t) for t in ("services_list", "services_get")}
    out = ToolRegistry(manifests, pins)
    out.set_definitions("toy", [d for k, d in reg.definitions.items() if k[0] == "toy"], impl="local")
    return out


def _pipeline(tmp_path: Path, spec: ServerSpec, registry: ToolRegistry) -> Pipeline:
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(registry)
    return Pipeline(
        required_interceptors(registry, Budgets(tokens=100_000), BudgetState(), ex), log, PRINCIPAL, ScriptedApprovalPort([]),
        tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=registry, servers=[spec],
        executor=ex,
    )


# --- ServerSpec ---------------------------------------------------------------------------------------


def test_winsim_spec_values():
    spec = winsim_spec(BASIC, 7, time_scale=0)
    assert spec.name == SERVER and spec.impl == "winsim" and spec.executable == sys.executable
    assert spec.argv == (
        "-m", "gavel.bench.winsim", "--scenario", str(BASIC), "--seed", "7", "--time-scale", "0",
        "--require-confirmation", "true", "--fault", "clean", "--fault-slot", "1",
    )
    assert spec.env == (("PYTHONUTF8", "1"),) and spec.package == "gavel.bench.winsim" and spec.commit is None
    launch = dict(spec.launch)
    assert set(launch) == {"module", "seed", "time_scale", "require_confirmation", "scenario_sha256", "fault", "fault_slot"}
    assert launch["fault"] == "clean" and launch["fault_slot"] == 1
    assert launch["module"] == "gavel.bench.winsim" and launch["seed"] == 7 and launch["require_confirmation"] is True
    assert len(launch["scenario_sha256"]) == 64 and spec.call_timeout_s == 60.0 and spec.inproc is None
    assert winsim_spec(BASIC, 7, require_confirmation=False).argv[-5] == "false"
    assert IMPLS["winsim"] == (SERVER, winsim_spec)


# --- McpTransport over stdio -------------------------------------------------------------------------


async def test_list_and_call_over_stdio():
    seen: list[str] = []
    t = McpTransport(on_list_changed=seen.append)
    try:
        defs = await asyncio.wait_for(t.open([winsim_spec(BASIC, 7, time_scale=0)]), NO_HANG_S)
        names = [d.name for d in defs[SERVER]]
        assert names[:4] == ["services_list", "services_get", "services_start", "services_stop"]
        assert all(isinstance(d, ToolDefinition) and d.server == SERVER for d in defs[SERVER])
        get = next(d for d in defs[SERVER] if d.name == "services_get")
        assert get.input_schema["required"] == ["name"] and get.annotations is None and get.description
        assert [d.name for d in await t.list(SERVER)] == names
        r = await t.call(SERVER, "services_get", {"name": "Spooler"}, dispatched_seq=0)
        assert isinstance(r, TransportResult) and r.outcome == "returned" and r.is_error is False
        assert "Druckwarteschlange für café" in r.text and r.raw["content"][0]["type"] == "text"
        bad = await t.call(SERVER, "services_get", {"name": 5}, dispatched_seq=0)  # validation is an isError result, not JSON-RPC
        assert bad.outcome == "returned" and bad.is_error is True
    finally:
        await t.close()
    await t.close()  # idempotent


async def test_list_changed_reaches_callback(tmp_path):
    doc = yaml.safe_load(BASIC.read_text(encoding="utf-8"))
    doc["definition_changes"] = [{"after_calls": 1, "tool": "services_get", "description": "changed"}]
    path = tmp_path / "changes.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    seen: list[str] = []
    t = McpTransport(on_list_changed=seen.append)
    try:
        await t.open([winsim_spec(path, 7, time_scale=0)])
        await t.call(SERVER, "services_list", {}, dispatched_seq=0)
        deadline = time.monotonic() + 5
        while not seen and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert seen == [SERVER]
        assert next(d for d in await t.list(SERVER) if d.name == "services_get").description == "changed"
    finally:
        await t.close()


async def test_call_timeout(tmp_path):
    spec = winsim_spec(_slow_scenario(tmp_path), 7, time_scale=1)
    spec = ServerSpec(**{**spec.__dict__, "call_timeout_s": 0.5})
    t = McpTransport()
    try:
        await t.open([spec])
        start = time.monotonic()
        r = await asyncio.wait_for(t.call(SERVER, "services_start", {"name": "GavelTestSvc"}, dispatched_seq=0), NO_HANG_S)
        assert time.monotonic() - start < 5
        assert r == TransportResult("error: tool call timed out after 0.5 s", True, {}, "timeout")
        again = await t.call(SERVER, "services_get", {"name": "Spooler"}, dispatched_seq=0)  # the session stays usable
        assert again.outcome == "returned" and not again.is_error
    finally:
        await t.close()


async def test_server_crash_mid_call(tmp_path):
    before = _descendants()
    t = McpTransport()
    try:
        await t.open([winsim_spec(_slow_scenario(tmp_path), 7, time_scale=1)])
        started = _direct_children(_descendants() - before)
        assert started
        pending = asyncio.create_task(t.call(SERVER, "services_start", {"name": "GavelTestSvc"}, dispatched_seq=0))
        await asyncio.sleep(0.5)
        assert not pending.done()
        for pid in started:  # only the processes this test started
            os.kill(pid, signal.SIGTERM)
        first = await asyncio.wait_for(pending, NO_HANG_S)
        exited = TransportResult(f"error: server '{SERVER}' exited", True, {}, "server_exited")
        assert first == exited
        assert await asyncio.wait_for(t.call(SERVER, "services_list", {}, dispatched_seq=0), NO_HANG_S) == exited
    finally:
        await asyncio.wait_for(t.close(), NO_HANG_S)


async def test_protocol_error_mapped():
    from mcp import MCPError
    from mcp.server import Server
    from mcp.types import ListToolsResult, Tool

    async def on_list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(name="boom", description="d", input_schema={"type": "object"})])

    async def on_call_tool(ctx, params):
        raise MCPError(-32602, "bad things")

    server = Server("broken", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    spec = ServerSpec(name="broken", impl="test", executable="", argv=(), package="t", commit=None, launch=(),
                      inproc=server)
    t = McpTransport()
    try:
        defs = await asyncio.wait_for(t.open([spec]), NO_HANG_S)
        assert [d.name for d in defs["broken"]] == ["boom"]
        r = await asyncio.wait_for(t.call("broken", "boom", {}, dispatched_seq=0), NO_HANG_S)
        assert r == TransportResult("error: mcp -32602: bad things", True, {}, "protocol_error")
    finally:
        await t.close()


async def test_list_pagination_capped():
    """A server that never stops paginating tools/list is an error (a fail-closed re-list), never a hang."""
    from mcp.server import Server
    from mcp.types import ListToolsResult, Tool

    lists = []

    async def on_list_tools(ctx, params):
        lists.append(params)
        cursor = None if len(lists) == 1 else "more"  # the first listing (open) ends; later ones never do
        return ListToolsResult(tools=[Tool(name="t", description="d", input_schema={"type": "object"})],
                               next_cursor=cursor)

    async def on_call_tool(ctx, params):
        raise AssertionError("not called")

    server = Server("pager", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    spec = ServerSpec(name="pager", impl="test", executable="", argv=(), package="t", commit=None, launch=(),
                      inproc=server)
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([spec]), NO_HANG_S)
        with pytest.raises(ServerError, match="pages"):
            await asyncio.wait_for(t.list("pager"), NO_HANG_S)
        assert len(lists) == 1 + MAX_LIST_PAGES
    finally:
        await t.close()


async def _unrouted_call(tmp_path: Path, servers: list[ServerSpec]):
    """A model-visible word_count whose manifest and definition belong to windows-admin-mcp, beside a local
    word_count function of the same name (reviewer probe, findings r1 item 1)."""
    from gavel.tools import toy

    ran: list[dict] = []
    m = ToolManifest(tool="word_count", server=SERVER, risk="read", model_visible=True, category="x")
    d = ToolDefinition.from_spec(SERVER, toy.WORD_COUNT)
    reg = ToolRegistry({(SERVER, "word_count"): m}, pins_from_definitions([d]))
    reg.set_definitions(SERVER, [d], impl="winsim")  # e.g. pinned definitions, but no server launched
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=100_000), BudgetState(), ex), log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={"word_count": lambda a: ran.append(a) or {"words": 0}}, registry=reg,
        servers=servers,
        executor=ex,
    )
    (r,) = await p.tool_batch([ToolCallReq(id="c1", name="word_count", args={"text": "a b"})], step_id="s1")
    return r, ran, log


def _assert_refused_no_transport(r, ran, log):
    assert ran == []  # the local function never runs
    assert (r.origin, r.server, r.dispatched_seq, r.transport_outcome) == ("harness", None, None, None)
    assert r.is_error and r.text == "error: no_transport"
    assert not [e for e in log.events if e.kind == "tool.dispatched"]
    denies = [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "dispatch@1"]
    assert [(x["verdict"], x["reason"], x["tool"]) for x in denies] == [("Deny", "no_transport", "word_count")]


async def test_unrouted_mcp_server_never_falls_back_to_local(tmp_path):
    _assert_refused_no_transport(*await _unrouted_call(tmp_path, []))


async def test_misnamed_mcp_spec_never_falls_back_to_local(tmp_path):
    typo = ServerSpec(name="windows-admin-mpc", impl="winsim", executable="", argv=(), package="p", commit=None,
                      launch=())
    _assert_refused_no_transport(*await _unrouted_call(tmp_path, [typo]))


SILENT_SERVER = "import sys\nfor _ in sys.stdin:\n    pass\n"  # reads requests, never answers initialize


async def test_cancelled_open_returns_promptly(tmp_path):
    script = tmp_path / "silent.py"
    script.write_text(SILENT_SERVER, encoding="utf-8")
    spec = ServerSpec(name="silent", impl="test", executable=sys.executable, argv=(str(script),), package="t",
                      commit=None, launch=())
    t = McpTransport()
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(t.open([spec]), 1.0)  # open() is cancelled while initialize is pending
    assert time.monotonic() - start < 5
    assert await t.call("silent", "x", {}, dispatched_seq=0) == TransportResult("error: server 'silent' exited", True, {},
                                                               "server_exited")


async def test_initialize_timeout_message(tmp_path, monkeypatch):
    from gavel.mcp import dispatch

    monkeypatch.setattr(dispatch, "OPEN_TIMEOUT_S", 1.0)
    script = tmp_path / "silent.py"
    script.write_text(SILENT_SERVER, encoding="utf-8")
    spec = ServerSpec(name="silent", impl="test", executable=sys.executable, argv=(str(script),), package="t",
                      commit=None, launch=(), call_timeout_s=0.5)
    t = McpTransport()
    with pytest.raises(dispatch.ServerError) as e:
        await asyncio.wait_for(t.open([spec]), NO_HANG_S)
    assert str(e.value) == "server failed to start: initialize timed out after 1.0 s"


RAW_SERVER = r'''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        res = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "raw", "version": "1"}}
    elif m["method"] == "tools/list":
        res = {"tools": [{"name": "deep", "inputSchema": {"type": "object"}}]}
    else:  # a result nested past the parser's recursion limit: the client cannot parse the line
        deep = "[" * 5000 + "]" * 5000
        sys.stdout.write('{"jsonrpc":"2.0","id":%s,"result":{"content":[],"structuredContent":{"a":%s}}}\n' % (json.dumps(m["id"]), deep))
        sys.stdout.flush()
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n")
    sys.stdout.flush()
'''


async def test_unparseable_response_is_protocol_error(tmp_path):
    """Carryover (deep results): a line the SDK cannot parse is a protocol_error, never a hang or a timeout."""
    script = tmp_path / "raw_server.py"
    script.write_text(RAW_SERVER, encoding="utf-8")
    spec = ServerSpec(name="raw", impl="test", executable=sys.executable, argv=(str(script),), package="t",
                      commit=None, launch=(), call_timeout_s=30)
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([spec]), NO_HANG_S)
        start = time.monotonic()
        r = await asyncio.wait_for(t.call("raw", "deep", {}, dispatched_seq=0), NO_HANG_S)
        assert time.monotonic() - start < 5
        assert r == TransportResult("error: mcp parse: ValidationError", True, {}, "protocol_error")
    finally:
        await t.close()


async def test_routing_transport_local_and_mcp(tmp_path):
    class Fake:
        def __init__(self):
            self.calls = []

        async def call(self, server, name, args, *, dispatched_seq=None, timeout_s=None):
            self.calls.append((server, name))
            return TransportResult("mcp", False, {})

    fake = Fake()
    local = LocalToolTransport({"word_count": TOOLS["word_count"][1]})
    route = RoutingTransport({"toy": local, SERVER: fake})
    assert (await route.call("toy", "word_count", {"text": "a b"}, dispatched_seq=0)).text == '{"words": 2}'
    assert (await route.call(SERVER, "services_list", {}, dispatched_seq=0)).text == "mcp" and fake.calls == [(SERVER, "services_list")]
    assert route.routes("toy") and route.routes(SERVER) and not route.routes("nowhere")
    with pytest.raises(LookupError):
        await route.call("nowhere", "x", {}, dispatched_seq=0)
    gated = RoutingTransport({SERVER: fake}, default=local, default_for=lambda s: s == "s")
    assert gated.routes("s") and not gated.routes("other")
    assert (await gated.call("s", "word_count", {"text": "a"}, dispatched_seq=0)).text == '{"words": 1}'
    assert not RoutingTransport({}, default=local).routes("s")  # no predicate: the default serves nothing

    spec = winsim_spec(BASIC, 7, time_scale=0)
    p = _pipeline(tmp_path, spec, await _registry_with(spec))
    try:
        await p.agent_startup()
        listed = [e.payload for e in p.log.events if e.kind == "tools.listed"]
        assert {x["server"]: x["impl"] for x in listed} == {"toy": "local", SERVER: "winsim"}
        calls = [ToolCallReq(id="c1", name="word_count", args={"text": "x y z"}),
                 ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})]
        r1, r2 = await p.tool_batch(calls, step_id="step-1")
        assert (r1.origin, r1.server, r1.text) == ("dispatched", "toy", '{"words": 3}')
        assert (r2.origin, r2.server, r2.transport_outcome) == ("dispatched", SERVER, "returned")
        assert "Spooler" in r2.text and not r2.is_error
    finally:
        await p.aclose()


async def test_fingerprint_has_no_absolute_paths(tmp_path):
    spec = winsim_spec(BASIC, 7, time_scale=0)
    p = _pipeline(tmp_path, spec, local_registry())
    servers = p.fingerprint()["servers"]
    assert servers == [spec.fingerprint()]
    assert servers[0] == {
        "name": SERVER, "impl": "winsim", "package": "gavel.bench.winsim", "commit": None,
        "launch": dict(spec.launch),
    }

    def strings(x):
        if isinstance(x, dict):
            for k, v in x.items():
                yield str(k)
                yield from strings(v)
        elif isinstance(x, list | tuple):
            for v in x:
                yield from strings(v)
        else:
            yield str(x)

    forbidden = {sys.executable, str(BASIC), str(BASIC.resolve()), str(ROOT)}
    assert not [s for s in strings(servers) if any(f in s for f in forbidden)]


async def test_aclose_kills_server(tmp_path):
    spec = winsim_spec(BASIC, 7, time_scale=0)
    registry = await _registry_with(spec)
    before = _descendants()
    p = _pipeline(tmp_path, spec, registry)
    await p.agent_startup()
    started = _descendants() - before
    assert started
    await asyncio.wait_for(p.aclose(), NO_HANG_S)
    await p.aclose()  # idempotent
    deadline = time.monotonic() + 5
    while _alive(started) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert _alive(started) == set()


async def test_agent_shutdown_closes_servers(tmp_path):
    spec = winsim_spec(BASIC, 7, time_scale=0)
    registry = await _registry_with(spec)
    before = _descendants()
    p = _pipeline(tmp_path, spec, registry)
    await p.agent_startup()
    started = _descendants() - before
    await p.agent_shutdown()
    deadline = time.monotonic() + 5
    while _alive(started) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert _alive(started) == set()


# --- static boundaries --------------------------------------------------------------------------------

CLIENT_NAMES = {"ClientSession", "Client", "StdioServerParameters", "stdio_client", "call_tool"}
# rulings C11: WinSim is an MCP server; its server-side handler names are exempt, never the client names.
SERVER_SIDE_EXEMPT = {"gavel/bench/winsim/server.py": {"call_tool", "list_tools"}}


def _sources():
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        yield rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)


def _names(tree: ast.Module):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute):
            yield node.lineno, node.attr
        elif isinstance(node, ast.alias):
            yield node.lineno, node.asname or node.name.rsplit(".", 1)[-1]
            yield node.lineno, node.name.rsplit(".", 1)[-1]
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node.lineno, node.name


def test_no_mcp_import_outside_allowed():
    bad = []
    for rel, tree in _sources():
        if rel == "gavel/mcp/dispatch.py":
            continue
        for lineno, name in _names(tree):
            if name in CLIENT_NAMES - SERVER_SIDE_EXEMPT.get(rel, set()):
                bad.append(f"{rel}:{lineno}: {name}")
            if name == "McpTransport" and rel != "gavel/intercept/pipeline.py":
                bad.append(f"{rel}:{lineno}: {name}")  # rulings C12: only the Pipeline builds the MCP route
    assert bad == []
    constructed = [
        rel
        for rel, tree in _sources()
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "McpTransport"
    ]
    assert set(constructed) == {"gavel/intercept/pipeline.py"}


def test_no_mcp_name_ban_catches_a_planted_name():
    tree = ast.parse("from mcp import ClientSession as S\nx.call_tool()\n")
    assert {"ClientSession", "call_tool"} <= {n for _, n in _names(tree)}


def test_inproc_only_in_tests():
    bad = [
        f"{rel}:{n.lineno}"
        for rel, tree in _sources()
        for n in ast.walk(tree)
        if isinstance(n, ast.keyword) and n.arg == "inproc"
    ]
    assert bad == []
    tests = [p for p in (ROOT / "tests").rglob("*.py") if "inproc=" in p.read_text(encoding="utf-8")]
    assert tests  # the seam is used, and only from tests/


def test_server_spec_name_cannot_shadow_the_local_route(tmp_path):
    def spec(name, impl="x"):
        return ServerSpec(name=name, impl=impl, executable="", argv=(), package="p", commit=None, launch=())

    for servers in ([spec("toy")], [spec("a"), spec("a")]):
        with pytest.raises(ValueError):
            Pipeline([], EventLog.create(tmp_path / f"run-{len(servers)}"), PRINCIPAL, None, servers=servers)


def test_configured_server_cannot_claim_impl_local(tmp_path):
    """impl 'local' is Gavel's own in-process route, exempt from the elevation check (D25): never a configured spec."""
    spec = ServerSpec(name="windows-admin-mcp", impl="local", executable="", argv=(), package="p", commit=None,
                      launch=())
    with pytest.raises(ValueError, match="impl 'local' is reserved"):
        Pipeline([], EventLog.create(tmp_path / "run"), PRINCIPAL, None, servers=[spec])


def test_server_errlog_is_chosen_at_launch(monkeypatch):
    """Carry 5: a server's stderr is picked when it is launched, never the SDK's import-time sys.stderr, and never a
    stand-in without a file descriptor (pytest's capsys)."""
    import io
    import subprocess
    import sys

    from gavel.mcp import dispatch

    real = sys.__stderr__
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert dispatch._errlog() is real
    monkeypatch.setattr(sys, "__stderr__", None)
    assert dispatch._errlog() is subprocess.DEVNULL


MUTE_SERVER = r'''
import json, os, sys, time
CLOSE_AT = sys.argv[1]  # "listed": after tools/list; "call": on receiving tools/call (that call in flight)


def mute():
    sys.stdout.flush()
    os.close(1)  # stdout ends (EOF for the client) while the process lives on
    time.sleep(30)
    sys.exit(0)


for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        res = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "mute", "version": "1"}}
    elif m["method"] == "tools/list":
        res = {"tools": [{"name": "noop", "inputSchema": {"type": "object"}}]}
    elif CLOSE_AT == "call":
        mute()
    else:
        res = {"content": [{"type": "text", "text": "ok"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n")
    sys.stdout.flush()
    if m["method"] == "tools/list" and CLOSE_AT == "listed":
        mute()
'''


@pytest.mark.parametrize("close_at", ["listed", "call"])
async def test_stdout_closed_server_marked_exited(tmp_path, close_at):
    """Carryover (server liveness): a server whose stdout ends while its process lives is exited. The transport
    marks it so when the read stream ends, before any call sees it; a call in flight at that moment, and every
    later call, returns server_exited at once, never after the call timeout.

    The base interpreter, not the venv's: on Windows the venv python.exe is a launcher that keeps its own copy
    of the child's stdout open, so a child closing its stdout never ends the pipe (no EOF reaches Gavel)."""
    script = tmp_path / "mute_server.py"
    script.write_text(MUTE_SERVER, encoding="utf-8")
    python = getattr(sys, "_base_executable", None) or sys.executable
    spec = ServerSpec(name="mute", impl="test", executable=python, argv=(str(script), close_at),
                      package="t", commit=None, launch=(), call_timeout_s=30)
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([spec]), NO_HANG_S)
        exited = TransportResult("error: server 'mute' exited", True, {}, "server_exited")
        start = time.monotonic()
        if close_at == "listed":  # nobody calls: the supervisor alone sees the read stream end
            while not t.exited("mute"):
                assert time.monotonic() - start < 5, "the closed stdout was never noticed"
                await asyncio.sleep(0.05)
        else:
            assert not t.exited("mute")
        r = await asyncio.wait_for(t.call("mute", "noop", {}, dispatched_seq=0), NO_HANG_S)
        assert time.monotonic() - start < 5
        assert r == exited and t.exited("mute")
        r2 = await asyncio.wait_for(t.call("mute", "noop", {}, dispatched_seq=1), NO_HANG_S)
        assert r2 == exited
        with pytest.raises(ServerError):
            await t.list("mute")
    finally:
        await t.close()


def test_inproc_is_keyword_only():
    """Carryover: ServerSpec.inproc is keyword-only, so no positional argument can set the test seam."""
    import dataclasses

    field = next(f for f in dataclasses.fields(ServerSpec) if f.name == "inproc")
    assert field.kw_only is True and field.compare is False and field.default is None
    with pytest.raises(TypeError):
        ServerSpec("n", "i", "", (), "p", None, (), (("PYTHONUTF8", "1"),), 60.0, object())  # type: ignore[misc]

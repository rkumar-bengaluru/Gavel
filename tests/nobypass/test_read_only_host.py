"""Read-only host mode (M4a C1-C3, Task 6b): no mutating call and no unsafe argument reaches a read-only server.

Every server here is an in-process stub (impl "wam" or "probes", so read-only by C1) that lists the committed pin
files' definitions. Nothing runs PowerShell or touches this machine. The recorded "transport calls" are those the
Pipeline's MCP transport received: the boundary a real WAM would sit behind.
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import tempfile
from pathlib import Path

import pytest
from conftest import ScriptedApprovalPort, registry_of
from fakes import svc_inventory_text
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept import pipeline as pipeline_module
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import DispatchRefused, Principal, ToolCall
from gavel.intercept.floor import floor_refusal
from gavel.intercept.pipeline import Pipeline
from gavel.intercept.tickets import DispatchTicket
from gavel.mcp.dispatch import McpTransport
from gavel.mcp.limits import ServerError
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, local_registry, wam
from gavel.tools.host_mode import (
    PROBES_SERVER_NAME,
    WAM_MUTATING,
    WAM_READ_TOOLS,
    ReadOnlyHostViolation,
    host_args_bad,
    host_args_ok,
)
from gavel.tools.manifest import load_manifests
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.policy import load_policy_bundle
from gavel.tools.registry import ToolRegistry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, wam_spec
from gavel.windows import host as windows_host

WAM = "windows-admin-mcp"
PROBES = PROBES_SERVER_NAME
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
SHIPPED = load_manifests(MANIFEST_ROOT)
WAM_DEFS = list(load_pinned_definitions(WAM, "wam").values())
PROBE_DEFS = list(load_pinned_definitions(PROBES, "probes").values())
ALL_42 = sorted(d.name for d in WAM_DEFS)
assert set(ALL_42) == WAM_READ_TOOLS | WAM_MUTATING and len(ALL_42) == 42
CONFIG = json.dumps({"safety": {"requireConfirmation": True}, "audit": {"path": "C:/wam-state/wam-audit.jsonl"}})
APPROVE = ApprovalDecision("approve", "human:p")
CONFIRM_FLOW = {"confirm_action", "pending_actions", "cancel_action"}


def _settings(n: int) -> settings:
    return settings(max_examples=n, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


@pytest.fixture(autouse=True)
def not_elevated(monkeypatch):
    monkeypatch.setattr(windows_host, "is_elevated", lambda: False)


class Stub(Server):
    """A server that lists the given pinned definitions and answers every call (config_get with confirmation on,
    probe_svc_inventory with two generic services)."""

    def __init__(self, name: str, defs) -> None:
        tools = [Tool(name=d.name, description=d.description, input_schema=d.input_schema, annotations=d.annotations)
                 for d in defs]

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=tools)

        async def on_call_tool(ctx, params):
            text = CONFIG if params.name == "config_get" else "ok"
            if params.name == "probe_svc_inventory":  # the batch's live-inventory read (M6 D13; R26 e)
                text = svc_inventory_text([{"name": "Spooler"}, {"name": "W32Time"}])
            return CallToolResult(content=[TextContent(type="text", text=text)])

        super().__init__(name, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def _specs() -> list[ServerSpec]:
    """Real WAM and gavel-probes, as read-only host mode sees them (impls wam and probes), served in-process."""
    return [
        ServerSpec(name=WAM, impl="wam", executable="", argv=(), package="p", commit=None, launch=(), call_timeout_s=5,
                   inproc=Stub(WAM, WAM_DEFS)),
        ServerSpec(name=PROBES, impl="probes", executable="", argv=(), package="p", commit=None, launch=(),
                   call_timeout_s=5, inproc=Stub(PROBES, PROBE_DEFS)),
    ]


def _winsim() -> ServerSpec:
    server = build_server(load_scenario(WINSIM_SCENARIO, clock=ManualClock(), seed=7))
    return ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=5, inproc=server)


def _pipeline(log: EventLog, servers, registry: ToolRegistry | None = None, decisions=(), port=None) -> Pipeline:
    if registry is None:
        registry = local_registry(servers)
        registry.set_definitions("toy", [], impl="local")  # as gavel run: no toy server beside a backend
    ex = InProcessChangeExecutor(registry, servers=servers)
    return Pipeline(
        required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL,
        port if port is not None else ScriptedApprovalPort([*decisions, *[APPROVE] * 20]),
        clock=lambda: 1000.0, registry=registry, servers=servers, executor=ex,
    )


def _record(p: Pipeline) -> list[tuple[str, str, dict]]:
    """Every call the Pipeline's MCP transport receives (server, tool, args)."""
    sent: list[tuple[str, str, dict]] = []
    inner = p._mcp.call

    async def call(server, name, args, **kw):
        sent.append((server, name, copy.deepcopy(args)))
        return await inner(server, name, args, **kw)

    p._mcp.call = call
    return sent


def _floor(log: EventLog) -> list[dict]:
    return [e.payload for e in log.events if e.kind == kinds.DECISION_MADE
            and e.payload["interceptor"] == "pipeline_floor@1"]


def _call(name: str, args: dict, server: str = WAM) -> ToolCall:
    return ToolCall.from_req(ToolCallReq(id="c1", name=name, args=args), SHIPPED[(server, name)])


async def _batch(calls: list[tuple[str, dict]], run_dir: Path):
    log = EventLog.create(run_dir)
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        reqs = [ToolCallReq(id=f"c{i}", name=n, args=a) for i, (n, a) in enumerate(calls)]
        await p.tool_batch(reqs, step_id="st")
    finally:
        await p.aclose()
        log.close()
    return sent, log, reqs


# --- the model's calls -------------------------------------------------------------------------------------

args_st = st.one_of(
    st.dictionaries(st.text(max_size=6), st.text(max_size=10), max_size=3),
    st.fixed_dictionaries({"name": st.one_of(st.sampled_from(["Spooler", "W32Time"]), st.text(max_size=10))}),
)


@_settings(40)
@given(st.lists(st.tuples(st.sampled_from(ALL_42), args_st), max_size=6))
def test_no_model_stream_reaches_a_mutating_wam_tool(calls):
    """A read-only registry over the wam pin file's 42 definitions and the shipped manifests; the human approves
    everything. Only reads with safe arguments reach the transport; every mutating call is refused by the floor."""
    with tempfile.TemporaryDirectory() as tmp:
        sent, log, reqs = asyncio.run(_batch(calls, Path(tmp) / "run"))
    tools = {name for _, name, _ in sent}
    assert tools <= WAM_READ_TOOLS | {d.name for d in PROBE_DEFS} and not tools & WAM_MUTATING
    assert all(host_args_ok(args) for _, _, args in sent)
    refused = {(d["call_id"], d["reason"]) for d in _floor(log)}
    for r in reqs:
        if r.name in WAM_MUTATING:
            assert (r.id, "read_only_host") in refused, r


async def test_safe_reads_still_dispatched(tmp_path):
    """The locks are not vacuous: a safe read reaches WAM; a mutating call and an unsafe argument do not."""
    calls = [("services_get", {"name": "Spooler"}), ("services_stop", {"name": "Spooler"}),
             ("services_get", {"name": "Spooler’; Stop-Service W32Time; ’"})]
    sent, log, _ = await _batch(calls, tmp_path / "run")
    startup = [(PROBES, "probe_host_info", {}), (WAM, "config_get", {})]  # the startup harness reads
    inventory = [(PROBES, "probe_svc_inventory", {})]  # the batch's live-inventory read (M6 D13; R26 e)
    assert sorted(sent) == sorted([*startup, *inventory, (WAM, "services_get", {"name": "Spooler"})])
    assert {(d["call_id"], d["reason"]) for d in _floor(log)} == {("c1", "read_only_host"), ("c2", "read_only_host_arg")}


@_settings(30)
@given(st.text(alphabet="'\"`$\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f\u00fc\u670d\nabcXYZ09 ;-", max_size=20))
def test_unicode_quote_args_never_dispatched(s):
    """s in every string property of every visible WAM read tool: what Lock 5 rejects never reaches the transport,
    and the floor logs read_only_host_arg for it."""
    probe = local_registry(_specs())
    probe.set_definitions(WAM, WAM_DEFS, impl="wam")
    calls = []
    for name, key in sorted(probe.visible().items()):
        props = probe.definitions[key].input_schema.get("properties", {})
        if key[0] == WAM and (args := {k: s for k, v in props.items() if v.get("type") == "string"}):
            calls.append((name, args))
    assert calls
    with tempfile.TemporaryDirectory() as tmp:
        sent, log, reqs = asyncio.run(_batch(calls, Path(tmp) / "run"))
    assert all(host_args_ok(args) for _, _, args in sent)
    refused = {(d["call_id"], d["reason"]) for d in _floor(log)}
    for r in reqs:
        if host_args_bad(r.args) is not None:
            assert (r.id, "read_only_host_arg") in refused, r
            assert all(name != r.name or args != r.args for _, name, args in sent)


# --- Lock 3: the Dispatcher ---------------------------------------------------------------------------------


async def _forged(tmp_path, call: ToolCall) -> tuple[str, list]:
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        before = list(sent)
        ticket = p._ticket_mint.mint(call, None, log.run_id, "st")  # a valid ticket: the floor and gates skipped
        with pytest.raises(DispatchRefused) as exc:
            await p._dispatcher.call(ticket, call, None, step_id="st")
        assert sent == before  # nothing sent
        assert not [e for e in log.events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("call_id") == call.id]
        return exc.value.reason, log.events
    finally:
        await p.aclose()
        log.close()


async def test_dispatcher_refuses_forged_ticket(tmp_path):
    reason, _ = await _forged(tmp_path, _call("services_stop", {"name": "Spooler"}))
    assert reason == "read_only_host"


async def test_dispatcher_refuses_bad_args_on_forged_ticket(tmp_path):
    reason, _ = await _forged(tmp_path, _call("services_get", {"name": "a\u2019b"}))
    assert reason == "read_only_host_arg"


async def test_dispatcher_refuses_relabelled_manifest_on_forged_ticket(tmp_path):
    """A forged ToolCall whose manifest claims services_stop is a plain read: the name still decides."""
    call = _call("services_stop", {"name": "Spooler"})
    fake = SHIPPED[(WAM, "services_get")].model_copy(update={"tool": "services_stop"})
    reason, _ = await _forged(tmp_path, ToolCall(call.id, WAM, call.name, call.args, call.args_hash, fake))
    assert reason == "read_only_host"


async def test_transport_boundary_sends_nothing_unsendable(tmp_path):
    """_send, the one place every sub-call path ends (the confirm flow's included), refuses without sending."""
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        before = list(sent)
        for name, args, reason in [("confirm_action", {"confirmationId": "x"}, "read_only_host"),
                                   ("cancel_action", {"confirmationId": "x"}, "read_only_host"),
                                   ("services_nuke", {}, "read_only_host"),
                                   ("pending_actions", {"q": "\u2019"}, "read_only_host_arg"),
                                   ("probex", {}, None)]:
            server = PROBES if name == "probex" else WAM
            tr = await p._dispatcher._send(server, name, args, dispatched_seq=0)
            assert tr.is_error and tr.text == f"error: {reason or 'read_only_host'}"
        assert sent == before
    finally:
        await p.aclose()
        log.close()


async def test_transport_boundary_refusal_is_logged_as_a_decision(tmp_path, monkeypatch):
    """A drift past _check (forged here: _check always passes) is refused at _send, and the refusal is a logged
    decision.made under the call's tool.dispatched, not only an error result."""
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        before = list(sent)
        d = p._dispatcher
        monkeypatch.setattr(d, "_check", lambda *a, **k: None)
        call = ToolCall.from_req(ToolCallReq(id="c9", name="services_stop", args={"name": "Spooler"}),
                                 SHIPPED[(WAM, "services_stop")])
        ticket = DispatchTicket("t9", log.run_id, None, WAM, "services_stop", "x", None, "model_call", "forged")
        result, seq = await d.call(ticket, call, None, step_id=None)
        assert result.is_error  # the confirm flow may still read (pending_actions); the write never leaves
        assert not {n for _, n, _ in sent[len(before):]} & WAM_MUTATING
        tail = [e for e in log.events if e.seq >= seq]
        assert tail[0].kind == kinds.TOOL_DISPATCHED
        refusals = [e for e in tail if e.kind == kinds.DECISION_MADE]
        assert [(e.payload["interceptor"], e.payload["reason"], e.payload["tool"], e.payload["effective"])
                for e in refusals] == [("dispatch@1", "read_only_host", "services_stop", "Deny")]
        assert refusals[0].parent_seq == seq
    finally:
        await p.aclose()
        log.close()


async def test_harness_read_refused_for_unsendable_or_bad_args(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        before = list(sent)
        with pytest.raises(DispatchRefused, match="^read_only_host_arg$"):
            await p._probe_read((PROBES, "probe_svc_state"), {"name": "a\u2019b"})
        with pytest.raises(DispatchRefused, match="^read_only_host$"):  # WinSim's probe, not a WAM read tool
            await p._probe_read((WAM, "sim_probe_svc_state"), {"name": "Spooler"})
        assert sent == before
        await p._probe_read((PROBES, "probe_svc_state"), {"name": "Spooler"})  # an allowed read still goes
        assert sent[len(before):] == [(PROBES, "probe_svc_state", {"name": "Spooler"})]
    finally:
        await p.aclose()
        log.close()


async def test_floor_refuses_harness_reads_when_lock_3_is_forged_away(tmp_path, monkeypatch):
    """C2: Locks 2 and 3 both apply to harness reads. With the Dispatcher's Lock 3 switched off, the floor's host
    check (Lock 2, then Lock 5) still refuses the executor's probe reads and the startup harness reads."""
    specs = _specs()
    reg = local_registry(specs)
    reg.set_definitions("toy", [], impl="local")
    restart = SHIPPED[(WAM, "config_get")].model_copy(update={"tool": "services_restart"})  # a relabelled write
    reg.manifests[(WAM, "services_restart")] = restart
    monkeypatch.setattr(pipeline_module, "check_pipeline", lambda *a: None)  # Lock 4 bypassed as well
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, specs, reg)
    p._dispatcher._read_only = frozenset()  # Lock 3 forged away
    sent = _record(p)
    try:
        await p._open_servers()
        with pytest.raises(DispatchRefused, match="^read_only_host$"):
            await p._probe_read((WAM, "sim_probe_svc_state"), {"name": "Spooler"})
        with pytest.raises(DispatchRefused, match="^read_only_host_arg$"):
            await p._probe_read((PROBES, "probe_svc_state"), {"name": "a’b"})
        reads = await p._run_harness_reads("startup")
        assert reads[f"{WAM}/services_restart"]["refused"] == "read_only_host"
        assert (WAM, "services_restart") not in {(s, n) for s, n, _ in sent}
        assert not [c for c in sent if c[1] in ("sim_probe_svc_state", "probe_svc_state")]
    finally:
        await p.aclose()
        log.close()
    # Never silent: one decision.made deny per refused read, from the floor, under its harness-read hook.
    denies = [(e.payload["interceptor"], e.payload["hook"], e.payload["tool"], e.payload["reason"])
              for e in log.events if e.kind == kinds.DECISION_MADE]
    assert denies == [
        ("pipeline_floor@1", "gavel.wrap_tool", "sim_probe_svc_state", "read_only_host"),
        ("pipeline_floor@1", "gavel.wrap_tool", "probe_svc_state", "read_only_host_arg"),
        ("pipeline_floor@1", "agent_startup", "services_restart", "read_only_host"),
    ]
    assert all(e.payload["verdict"] == "Deny" for e in log.events if e.kind == kinds.DECISION_MADE)


# --- Lock 4: construction and startup ----------------------------------------------------------------------


def _overlay(tmp_path: Path, tool: str, body: str) -> Path:
    root = tmp_path / "policy"
    (root / "manifests" / "windows_admin_mcp").mkdir(parents=True)
    (root / "manifests" / "windows_admin_mcp" / f"{tool}.yaml").write_text(body, encoding="utf-8")
    return root


RELABEL = "tool: services_stop\nserver: windows-admin-mcp\ncategory: services\nmodel_visible: true\nrisk: read\n"


def test_relabelled_mutating_manifest_refused_at_construction(tmp_path):
    bundle = load_policy_bundle(_overlay(tmp_path, "services_stop", RELABEL))
    log = EventLog.create(tmp_path / "run")
    try:
        specs = _specs()
        with pytest.raises(ReadOnlyHostViolation, match="services_stop"):
            _pipeline(log, specs, local_registry(specs, policy=bundle))
    finally:
        log.close()


def test_relabelled_mutating_manifest_allowed_on_winsim(tmp_path):
    bundle = load_policy_bundle(_overlay(tmp_path, "services_stop", RELABEL))
    log = EventLog.create(tmp_path / "run")
    try:
        specs = [_winsim()]
        p = _pipeline(log, specs, local_registry(specs, policy=bundle))
        assert not p.registry.read_only_host
    finally:
        log.close()


def test_bare_registry_pipeline_still_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(wam, "resolve_node", lambda: ("C:\\fake\\node.exe", 24))
    log = EventLog.create(tmp_path / "run")
    try:
        p = Pipeline([], log, PRINCIPAL, None, servers=[wam_spec(tmp_path.resolve(), tmp_path / "state")],
                     registry=ToolRegistry({}, {}))
        assert p.registry.read_only_host
        call = _call("services_stop", {"name": "Spooler"})
        assert floor_refusal(call, p.registry)[0] == "read_only_host"
        assert floor_refusal(call, p.registry, visible_only=False)[0] == "read_only_host"
    finally:
        log.close()


def test_unknown_wam_tool_refused():
    """A WAM upgrade lists services_nuke and someone gives it a read manifest: hidden, and the floor refuses it."""
    nuke = SHIPPED[(WAM, "services_get")].model_copy(update={"tool": "services_nuke"})
    reg = registry_of([nuke, SHIPPED[(WAM, "services_get")]])
    reg.bind_enforcers(["arg_validate"])  # no Pipeline here: arg_validate enforces `inventory` (M6 D13, D26; R26 a)
    assert set(reg.visible()) == {"services_get", "services_nuke"}
    reg.mark_read_only_host()
    assert set(reg.visible()) == {"services_get"}
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_nuke", args={}), nuke)
    assert floor_refusal(call, reg)[0] == "read_only_host"
    assert floor_refusal(call, reg, visible_only=False)[0] == "read_only_host"


def test_harness_inverse_refused_by_floor():
    reg = registry_of([SHIPPED[(WAM, "services_start")], SHIPPED[(WAM, "services_stop")]])
    reg.mark_read_only_host()
    refusal = floor_refusal(_call("services_start", {"name": "Spooler"}), reg, visible_only=False)
    assert refusal is not None and refusal[0] == "read_only_host"
    assert "read-only mode on this machine; 'services_start' changes the system" in refusal[1]


async def test_harness_rollback_action_never_sent(tmp_path):
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        await p.agent_startup()
        before = list(sent)
        stop = _call("services_stop", {"name": "Spooler"})
        with pytest.raises(DispatchRefused, match="^read_only_host$"):
            await p._harness_action(_call("services_start", {"name": "Spooler"}), step_id="st", rollback_of=stop)
        assert sent == before
    finally:
        await p.aclose()
        log.close()


async def test_confirm_flow_never_sends_on_read_only_server(tmp_path, monkeypatch):
    log = EventLog.create(tmp_path / "run")
    specs = _specs()
    reg = local_registry(specs)
    reg.manifests[(WAM, "services_get")] = SHIPPED[(WAM, "services_get")].model_copy(
        update={"native_gate": "confirm_id"})  # an edited manifest: WAM would ask for confirm_action
    try:
        with pytest.raises(ReadOnlyHostViolation, match="services_get"):  # Lock 4, widened to native gates
            _pipeline(log, specs, reg)
        monkeypatch.setattr(pipeline_module, "check_pipeline", lambda *a: None)  # bypassed: the other locks hold
        p = _pipeline(log, specs, reg)
        sent = _record(p)
        try:
            await p.agent_startup()
            assert "services_get" not in p.registry.visible()
            await p.tool_batch([ToolCallReq(id="c1", name="services_get", args={"name": "Spooler"})], step_id="st")
            call = ToolCall.from_req(ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"}),
                                     reg.manifests[(WAM, "services_get")])
            ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
            with pytest.raises(DispatchRefused, match="^read_only_host$"):
                await p._dispatcher.call(ticket, call, None, step_id="st")
        finally:
            await p.aclose()
        assert not {name for _, name, _ in sent} & (CONFIRM_FLOW | {"services_get"})
        assert ("c1", "read_only_host") in {(d["call_id"], d["reason"]) for d in _floor(log)}
    finally:
        log.close()


async def test_startup_halts_if_a_mutating_tool_would_be_visible(tmp_path, monkeypatch):
    monkeypatch.setattr(ToolRegistry, "_host_filter", lambda self, visible: visible)  # Lock 1 broken
    log = EventLog.create(tmp_path / "run")
    p = _pipeline(log, _specs())
    sent = _record(p)
    try:
        result = await run("t", profile=load_profile("test-frontier"), port=p, log=log, principal="u",
                           budgets=Budgets(tokens=10**6), budget_state=BudgetState())
    finally:
        log.close()
    finished = log.events[-1].payload
    assert result.status == "halted" and result.steps == 0
    assert finished["reason"] == "read_only_host:services_start,services_stop"
    assert sent == []  # halted before the startup harness reads: nothing was sent at all
    listed = [e.payload for e in log.events if e.kind == kinds.TOOLS_LISTED]
    assert listed and all(x["host_mode"] == "read_only" for x in listed)


async def test_winsim_unaffected(tmp_path):
    """The same calls on WinSim: services_stop still reaches approval, and Lock 5 does not apply."""
    log = EventLog.create(tmp_path / "run")
    port = ScriptedApprovalPort([ApprovalDecision("reject", "human:p")])
    specs = [_winsim()]
    p = _pipeline(log, specs, port=port)
    try:
        await p.agent_startup()
        assert not p.registry.read_only_host and "services_stop" in p.registry.visible()
        await p.tool_batch([ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"})], step_id="st")
        await p.tool_batch([ToolCallReq(id="c2", name="services_get", args={"name": "a\u2019b"})], step_id="s2")
    finally:
        await p.aclose()
        log.close()
    assert len(port.cards) == 1
    assert not [d for d in _floor(log) if d["reason"].startswith("read_only_host")]
    assert all("host_mode" not in e.payload for e in log.events if e.kind == kinds.TOOLS_LISTED)


def test_elevated_pipeline_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_host, "is_elevated", lambda: True)
    log = EventLog.create(tmp_path / "run")
    try:
        probes = _specs()[1]
        with pytest.raises(ReadOnlyHostViolation, match="^elevated$"):
            Pipeline([], log, PRINCIPAL, None, servers=[probes], registry=ToolRegistry({}, {}))
        replayed = ServerSpec(name=PROBES, impl="probes", executable=sys.executable, argv=(), package="p",
                              commit=None, launch=(), replayed=True)
        p = Pipeline([], log, PRINCIPAL, None, "replay", servers=[replayed], registry=ToolRegistry({}, {}))
        assert p.registry.read_only_host  # replay reaches no machine: not refused, still read-only
    finally:
        log.close()


# --- C1: _streams launches nothing for a spec that should launch nothing ------------------------------------


@pytest.mark.parametrize("make", [
    lambda code: ServerSpec(name="w", impl="winsim", executable=sys.executable, argv=("-c", code), package="p",
                            commit=None, launch=()),
    lambda code: ServerSpec(name="w", impl="winsim", executable="C:\\nowhere\\node.exe", argv=("index.js",),
                            package="p", commit=None, launch=()),
    lambda code: ServerSpec(name="r", impl="wam", executable=sys.executable, argv=("-c", code), package="p",
                            commit=None, launch=(), replayed=True),
    lambda code: ServerSpec(name="e", impl="test", executable="", argv=("-c", code), package="p", commit=None,
                            launch=()),
], ids=["winsim-other-argv", "winsim-node", "replayed", "no-executable"])
async def test_streams_refuses_mislabelled_winsim(tmp_path, make):
    marker = tmp_path / "started"
    spec = make(f"open({str(marker)!r}, 'w').close()")
    with pytest.raises(ServerError, match="server failed to start: (impl 'winsim' must launch gavel.bench.winsim"
                                          "|server '.' was rebuilt by replay|server '.' has no executable)"):
        await McpTransport().open([spec])
    assert not marker.exists()  # nothing was started


def test_dispatch_under_600_lines():
    path = Path(__file__).resolve().parents[2] / "gavel" / "mcp" / "dispatch.py"
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 600


async def test_network_egress_tools_refused(tmp_path):
    """Task 8 (Owner answer 2): network_ping, network_check_port and network_dns stay in C2's WAM_READ_TOOLS, so
    only model_visible hides them. A model call to each is refused with a decision.made deny and never sent."""
    calls = [("network_ping", {"host": "127.0.0.1"}), ("network_check_port", {"host": "127.0.0.1", "port": 80}),
             ("network_dns", {"name": "localhost"})]
    sent, log, reqs = await _batch(calls, tmp_path / "run")
    assert not {name for _, name, _ in sent} & {n for n, _ in calls}
    denied = {e.payload["call_id"]: e.payload for e in log.events if e.kind == kinds.DECISION_MADE
              and e.payload.get("call_id") in {r.id for r in reqs}}
    assert {(i, d["interceptor"], d["effective"], d["reason"], d["tool"]) for i, d in denied.items()} == {
        (r.id, "pipeline_floor@1", "Deny", "read_only_host", r.name) for r in reqs}


# --- M4b-1 Task 9: gavel-actions never runs here (D12, F11) -----------------------------------------------------


def test_read_only_host_refuses_actions():
    """host_allows admits no gavel-actions tool: its manifests are writes on a server outside the name clause."""
    from gavel.tools.host_mode import host_allows, sendable

    for key in (("gavel-actions", "action_task_restore_xml"), (WAM, "sim_action_task_restore_xml")):
        assert host_allows(key, SHIPPED[key]) is False, key
        assert not sendable(*key)
    forged = SHIPPED[("gavel-actions", "action_task_restore_xml")].model_copy(update={"risk": "read",
                                                                                      "implements": None})
    assert host_allows(("gavel-actions", "action_task_restore_xml"), forged) is False  # the name clause still refuses


def test_actions_impl_is_read_only_host(tmp_path, monkeypatch):
    """F11: actions_spec() is read-only, so a Pipeline configured with it is read-only host mode (nothing is
    launched here: the Pipeline is only built); `gavel tools pin --impl actions` refuses an elevated token (exit 2)
    before launching anything."""
    from gavel.cli import tools as cli_tools
    from gavel.tools.servers import actions_spec

    spec = actions_spec(list_only=True)
    assert spec.read_only is True and actions_spec().read_only is True
    log = EventLog.create(tmp_path / "run")
    registry = local_registry([spec])
    p = _pipeline(log, [spec], registry=registry)
    assert p.registry.read_only_host is True
    log.close()
    launched: list = []
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: True)
    monkeypatch.setattr(cli_tools.Pipeline, "list_definitions", staticmethod(lambda s: launched.append(s)))
    assert cli_tools.cmd_pin("actions", None, 0, yes=True) == 2
    assert launched == []


def test_pin_launches_actions_only_list_only(monkeypatch):
    """F11: the pin's spec for impl actions is the list-only server; nothing else is launched."""
    from gavel.cli import tools as cli_tools

    spec = cli_tools._spec("actions", None, 0, None, Path("."))
    assert spec.impl == "actions" and spec.argv[-1] == "--list-only" and dict(spec.launch)["list_only"] is True


async def test_harness_restore_action_never_sent_in_read_only_mode(tmp_path):
    """A rollback restore aimed at gavel-actions on this machine is refused by the floor (read_only_host) and never
    reaches the transport, even with a valid rollback ticket path."""
    from gavel.tools.servers import actions_spec

    specs = [*_specs(), actions_spec(list_only=True)]
    log = EventLog.create(tmp_path / "run")
    registry = local_registry(specs)
    p = _pipeline(log, specs[:2], registry=registry)  # the in-process stubs; actions only marks the registry
    sent = _record(p)
    try:
        await p.agent_startup()
        from gavel.tools.registry import ToolDefinition

        registry.set_definitions("gavel-actions", [ToolDefinition("gavel-actions", "action_task_restore_xml", "d",
                                                                  {"type": "object"})], impl="actions")
        sched = SHIPPED[(WAM, "scheduler_delete")]
        action = ToolCall.from_req(ToolCallReq(id="r1", name="action_task_restore_xml",
                                               args={"xml": "<Task/>", "path": "\\gavel\\", "name": "t1"}),
                                   SHIPPED[("gavel-actions", "action_task_restore_xml")])
        action = ToolCall(action.id, "gavel-actions", action.name, action.args, action.args_hash, action.manifest)
        original = ToolCall.from_req(ToolCallReq(id="c1", name="scheduler_delete",
                                                 args={"taskPath": "\\gavel\\", "taskName": "t1"}), sched)
        before = list(sent)
        with pytest.raises(DispatchRefused, match="read_only_host"):
            await p._harness_action(action, step_id="st", rollback_of=original)
        assert sent == before
    finally:
        await p.aclose()
        log.close()

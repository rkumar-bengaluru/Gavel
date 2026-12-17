"""Harness reads and the WAM startup check (Task 12): config_get through the Dispatcher, never model-visible."""

from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path

import pytest
from conftest import (
    FakeAdapter,
    RecordingTransport,
    ScriptedApprovalPort,
    make_response,
    manifest_field_reads,
)
from test_mcp_dispatch import _alive, _descendants

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.render import render
from gavel.intercept.builtin.wam_config import WamConfigGate
from gavel.intercept.bundle import BundleMissing, check_bundle, required_interceptors
from gavel.intercept.contract import (
    DispatchRefused,
    Halt,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    Transform,
)
from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import Dispatcher, RoutingTransport
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, TOOLS, local_registry
from gavel.tools.manifest import ServerPin, ToolManifest, load_manifests
from gavel.tools.registry import ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec, winsim_spec
from gavel.tools.wam import WAM_PIN

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "gavel"
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
SERVER = "windows-admin-mcp"
KEY = (SERVER, "config_get")
READ_KEY = "windows-admin-mcp/config_get"
HARNESS_ONLY = ("sim_state_dump", "sim_probe_host_info")  # reads that run whatever the startup gates decide
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
HIDDEN_READ = ToolManifest(
    tool="config_get", server=SERVER, category="safety", model_visible=False, risk="read",
    harness_read={"at": "startup"},
)
PROBE_READ = ToolManifest(
    tool="sim_probe_svc_state", server=SERVER, category="safety", model_visible=False, risk="read",
    harness_read={"at": "probe", "args": {"name": "^[A-Za-z]+$"}},
)
PROBE_KEY = (SERVER, "sim_probe_svc_state")
NO_HANG_S = 20.0


# --- Dispatcher.harness_read, against a recording transport --------------------------------------------


def _dispatcher(tmp_path: Path) -> tuple[Dispatcher, RecordingTransport, EventLog]:
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    routes = {s: t for s in ("toy", SERVER)}
    return Dispatcher(RoutingTransport(routes), b"k" * 32, log, lambda: 1000.0, on_behalf_of="u"), t, log


async def test_harness_read_writes_dispatched_and_result(tmp_path):
    d, t, log = _dispatcher(tmp_path)
    r = await d.harness_read(KEY, HIDDEN_READ, "ok")
    assert t.calls == [(SERVER, "config_get", {})]
    assert r.text == json.dumps({"ok": "config_get", "n": 1}) and r.is_error is False
    dispatched, result = log.events
    assert dispatched.kind == "tool.dispatched" and dispatched.actor == "harness"
    assert dispatched.payload == {
        "purpose": "harness_read", "server": SERVER, "tool": "config_get", "args_hash": sha256_hex({}),
        "reason": "startup",
    }
    assert dispatched.step_id is None and dispatched.approval_id is None
    assert result.kind == "tool.result" and result.actor == f"server:{SERVER}"
    assert result.parent_seq == dispatched.seq and "call_id" not in result.payload
    assert result.payload == {
        "purpose": "harness_read", "server": SERVER, "tool": "config_get", "text": r.text, "is_error": False,
        "transport_outcome": "returned", "reason": "startup",
    }


async def test_harness_read_requires_the_manifest_field(tmp_path):
    """Only a manifest that declares harness_read is read: the shipped hidden tools that do not are refused."""
    d, t, log = _dispatcher(tmp_path)
    shipped = load_manifests(MANIFEST_ROOT)
    for key in [(SERVER, "pending_actions"), (SERVER, "confirm_action"), (SERVER, "audit_query"),
                (SERVER, "cancel_action"), (SERVER, "config_reload")]:
        m = shipped[key]
        assert m.harness_read is None
        with pytest.raises(DispatchRefused) as e:
            await d.harness_read(key, m, "ok")
        assert e.value.reason == "not_a_harness_read"
    assert t.calls == [] and log.events == []


async def test_harness_read_requires_hidden_read_manifest_and_ok_pin(tmp_path):
    d, t, log = _dispatcher(tmp_path)
    cases = [
        (None, "ok"),
        (HIDDEN_READ.model_copy(update={"risk": "write"}), "ok"),
        (HIDDEN_READ.model_copy(update={"model_visible": True}), "ok"),
        (HIDDEN_READ, "changed"),
        (HIDDEN_READ, "unpinned"),
    ]
    for manifest, pin in cases:
        with pytest.raises(DispatchRefused) as e:
            await d.harness_read(KEY, manifest, pin)
        assert e.value.reason == "not_a_harness_read"
    assert t.calls == [] and log.events == []
    await d.harness_read(KEY, HIDDEN_READ, "ok")
    assert len(t.calls) == 1


async def test_harness_read_refuses_mutating_and_mismatched(tmp_path):
    d, t, log = _dispatcher(tmp_path)
    shipped = load_manifests(MANIFEST_ROOT)
    for key, m in [
        ((SERVER, "services_stop"), shipped[(SERVER, "services_stop")]),
        ((SERVER, "services_start"), shipped[(SERVER, "services_start")]),
        ((SERVER, "services_stop"), HIDDEN_READ),  # manifest/key mismatch
        (KEY, HIDDEN_READ.model_copy(update={"tool": "services_stop"})),  # listed key, another tool's manifest
        (KEY, HIDDEN_READ.model_copy(update={"server": "toy"})),
        (("toy", "word_count"), shipped[("toy", "word_count")]),  # a model-visible read, no harness_read
    ]:
        with pytest.raises(DispatchRefused) as e:
            await d.harness_read(key, m, "ok")
        assert e.value.reason == "not_a_harness_read"
    assert t.calls == [] and log.events == []


async def test_harness_read_refuses_unrouted_server(tmp_path):
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    d = Dispatcher(RoutingTransport({"toy": t}), b"k" * 32, log, lambda: 1000.0, on_behalf_of="u")
    with pytest.raises(DispatchRefused) as e:
        await d.harness_read(KEY, HIDDEN_READ, "ok")
    assert e.value.reason == "no_transport" and t.calls == [] and log.events == []


async def test_harness_read_args_allowlist_and_patterns(tmp_path):
    """args must have exactly the manifest's keys, each a str fullmatching its pattern."""
    d, t, log = _dispatcher(tmp_path)
    r = await d.harness_read(PROBE_KEY, PROBE_READ, "ok", {"name": "Spooler"}, reason="probe")
    assert t.calls == [(SERVER, "sim_probe_svc_state", {"name": "Spooler"})] and not r.is_error
    dispatched, result = log.events
    assert dispatched.payload["args_hash"] == sha256_hex({"name": "Spooler"})
    assert dispatched.payload["reason"] == result.payload["reason"] == "probe"
    for args in [{"name": "Spo*"}, {}, None, {"name": "x", "y": 1}, {"y": "x"}, {"name": 5}, {"name": "Spooler" + chr(10)},
                 {"name": ["Spooler"]}, {"Name": "Spooler"}]:
        with pytest.raises(DispatchRefused) as e:
            await d.harness_read(PROBE_KEY, PROBE_READ, "ok", args, reason="probe")
        assert e.value.reason == "not_a_harness_read", args
    with pytest.raises(DispatchRefused):  # a startup read takes no args
        await d.harness_read(KEY, HIDDEN_READ, "ok", {"name": "Spooler"})
    assert len(t.calls) == 1 and len(log.events) == 2


async def test_harness_read_patterns_are_ascii(tmp_path):
    """Task 7 review carry: a pattern's \\w and \\d match ASCII only, so no non-ASCII name reaches a probe."""
    d, t, _ = _dispatcher(tmp_path)
    for pattern, bad, good in ((r"^\w+$", "Spöoler", "Spooler_1"), (r"^\d+$", "١٢", "12"), (r"^(?i:k)$", "K", "k")):
        m = PROBE_READ.model_copy(update={"harness_read": PROBE_READ.harness_read.model_copy(update={"args": {"name": pattern}})})
        with pytest.raises(DispatchRefused):
            await d.harness_read(PROBE_KEY, m, "ok", {"name": bad}, reason="probe")
        await d.harness_read(PROBE_KEY, m, "ok", {"name": good}, reason="probe")
    assert [c[2]["name"] for c in t.calls] == ["Spooler_1", "12", "k"]


async def test_harness_read_reason_must_match_at(tmp_path):
    """A startup read cannot be issued as a probe, nor a probe at startup or shutdown."""
    d, t, log = _dispatcher(tmp_path)
    for key, m, args, reason in [
        (KEY, HIDDEN_READ, None, "probe"), (KEY, HIDDEN_READ, None, "shutdown"), (KEY, HIDDEN_READ, None, "other"),
        (PROBE_KEY, PROBE_READ, {"name": "Spooler"}, "startup"),
        (PROBE_KEY, PROBE_READ, {"name": "Spooler"}, "shutdown"),
    ]:
        with pytest.raises(DispatchRefused) as e:
            await d.harness_read(key, m, "ok", args, reason=reason)
        assert e.value.reason == "not_a_harness_read"
    assert t.calls == [] and log.events == []


def test_registry_harness_reads_by_at():
    ms = {(m.server, m.tool): m for m in (
        HIDDEN_READ, PROBE_READ,
        HIDDEN_READ.model_copy(update={"tool": "b_dump", "harness_read": HIDDEN_READ.harness_read.model_copy(
            update={"at": "shutdown"})}),
        HIDDEN_READ.model_copy(update={"server": "a", "tool": "z", "harness_read": None}),
        HIDDEN_READ.model_copy(update={"server": "a", "tool": "cfg"}),
    )}
    reg = ToolRegistry(ms, {})
    assert reg.harness_reads("startup") == [("a", "cfg"), KEY]
    assert reg.harness_reads("probe") == [PROBE_KEY]
    assert reg.harness_reads("shutdown") == [(SERVER, "b_dump")]
    assert reg.harness_reads("other") == []


def test_config_get_manifest_shipped():
    m = load_manifests(MANIFEST_ROOT)[KEY]
    assert (m.tool, m.server, m.category, m.model_visible, m.risk) == ("config_get", SERVER, "safety", False, "read")
    assert m.server_pin == ServerPin(package="windows-admin-mcp@1.1.0", commit=WAM_PIN.commit[:7])
    text = (MANIFEST_ROOT / "windows_admin_mcp" / "config_get.yaml").read_text(encoding="utf-8")
    assert "model_visible: false  # harness-only" in text


# --- WamConfigGate -------------------------------------------------------------------------------------


def _ctx(reads: dict | None) -> InterceptContext:
    attrs = {} if reads is None else {"harness_reads": reads}
    return InterceptContext(
        hook=Hook.AGENT_STARTUP, run_id="r", step_id=None, seq=0, mode="live", principal=PRINCIPAL,
        actor="harness", on_behalf_of="u", history=None, attrs=attrs,  # type: ignore[arg-type]
    )


def _cfg(require: object) -> str:
    return json.dumps({"safety": {"requireConfirmation": require}}, indent=2)


async def test_wam_config_gate_verdicts():
    g = WamConfigGate()
    assert (g.id, g.priority, g.mode, g.hooks) == ("wam_config", 10, "enforce", frozenset({Hook.AGENT_STARTUP}))
    assert await g.evaluate(_ctx(None)) is None
    assert await g.evaluate(_ctx({})) is None
    assert await g.evaluate(_ctx({"other/x": {"text": "", "is_error": True}})) is None
    cases = [
        ({"text": _cfg(True), "is_error": True}, Halt("wam_config_unreadable")),
        ({"text": "not json", "is_error": False}, Halt("wam_config_unreadable")),
        ({"text": "[1, 2]", "is_error": False}, Halt("wam_config_unreadable")),
        ({"text": "{}", "is_error": False}, Halt("wam_confirmation_off")),
        ({"text": _cfg(False), "is_error": False}, Halt("wam_confirmation_off")),
        ({"text": _cfg("true"), "is_error": False}, Halt("wam_confirmation_off")),
        ({"text": _cfg(1), "is_error": False}, Halt("wam_confirmation_off")),
        ({"text": _cfg(True), "is_error": False}, None),
        ({"is_error": False}, Halt("wam_config_unreadable")),  # no text: unreadable, not a host error
        ("not a dict", Halt("wam_config_unreadable")),
        ({"text": "", "is_error": True, "refused": "not_a_harness_read"},
         Halt("wam_config_unreadable:not_a_harness_read")),
        ({"text": "", "is_error": True, "refused": "no_transport"}, Halt("wam_config_unreadable:no_transport")),
    ]
    for read, want in cases:
        assert await g.evaluate(_ctx({READ_KEY: read})) == want, read


def _spec(**kw) -> ServerSpec:
    return winsim_spec(BASIC, 7, time_scale=0, **kw)


def test_wam_config_gate_required_when_wam_configured(tmp_path):
    reg = local_registry()
    ex = InProcessChangeExecutor(reg)
    base = required_interceptors(reg, Budgets(tokens=10), BudgetState(), ex)
    assert "wam_config" in {i.id for i in base} and any(isinstance(i, WamConfigGate) for i in base)
    without = [i for i in base if i.id != "wam_config"]
    check_bundle(without, "live")  # no WAM server configured: not required
    check_bundle(without, "live", [])
    with pytest.raises(BundleMissing) as e:
        check_bundle(without, "live", [_spec()])
    assert e.value.missing == ["wam_config"]
    for run_mode in ("live", "replay", "bench"):  # enforce, whatever the run mode
        with pytest.raises(BundleMissing):
            check_bundle([*without, WamConfigGate(mode="shadow")], run_mode, [_spec()])
    check_bundle(base, "live", [_spec()])
    other = ServerSpec(name="other", impl="x", executable="", argv=(), package="p", commit=None, launch=())
    check_bundle(without, "live", [other])


async def test_pipeline_refuses_start_without_wam_config_gate(tmp_path):
    spec = _spec()
    reg = await _registry(spec)
    ex = InProcessChangeExecutor(reg)
    ics = [i for i in required_interceptors(reg, Budgets(tokens=10**6), BudgetState(), ex) if i.id != "wam_config"]
    log = EventLog.create(tmp_path / "run")
    p = Pipeline(ics, log, PRINCIPAL, ScriptedApprovalPort([]), registry=reg, servers=[spec], executor=ex)
    try:
        with pytest.raises(BundleMissing):
            await asyncio.wait_for(p.agent_startup(), NO_HANG_S)
    finally:
        await p.aclose()
    assert log.events[-1].payload == {"status": "refused_to_start", "missing": ["wam_config"]}
    assert not [e for e in log.events if e.kind == "tool.dispatched"]  # no read before the bundle check


# --- startup against stdio WinSim ----------------------------------------------------------------------


async def _registry(spec: ServerSpec) -> ToolRegistry:
    """The shipped manifests (config_get among them); pins from WinSim's live definitions (files: Task 13)."""
    reg = local_registry()
    out = ToolRegistry(dict(reg.manifests), dict(reg.pins) | pins_from_definitions(await Pipeline.list_definitions(spec)))
    out.set_definitions("toy", [d for k, d in reg.definitions.items() if k[0] == "toy"], impl="local")
    return out


async def _loop(tmp_path: Path, spec: ServerSpec, script: list, registry: ToolRegistry | None = None, extra=()):
    profile = load_profile("test-frontier")
    reg = registry or await _registry(spec)
    state = BudgetState()
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, script)
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        [*extra, *required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex)], log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=adapter,
        executor=ex,
    )
    result = await asyncio.wait_for(
        run("count", profile=profile, port=p, log=log, principal="u", budget_state=state), NO_HANG_S
    )
    return result, log, adapter, p


async def test_startup_reads_config_before_gates(tmp_path):
    result, log, _, _ = await _loop(tmp_path, _spec(), [make_response("done")])
    assert result.status == "completed"
    kinds_ = [e.kind for e in log.events]
    i_disp = kinds_.index("tool.dispatched")
    assert kinds_[i_disp + 1] == "tool.result"
    assert max(i for i, k in enumerate(kinds_) if k == "tools.listed") < i_disp
    gate = next(e for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "wam_config@2")
    assert gate.payload["hook"] == "agent_startup" and gate.payload["verdict"] == "Abstain"
    assert gate.seq > i_disp + 1 and gate.seq < kinds_.index("input.received")
    res = log.events[i_disp + 1]
    assert res.payload["purpose"] == "harness_read" and res.payload["tool"] == "config_get"
    assert json.loads(res.payload["text"])["safety"]["requireConfirmation"] is True
    assert [(e.payload["purpose"], e.payload["tool"]) for e in log.events if e.kind == "tool.dispatched"] == [
        ("harness_read", "config_get"), ("harness_read", "sim_probe_host_info"),  # D25: the target's elevation
        ("harness_read", "sim_state_dump"),  # the shutdown state dump
    ]


async def test_harness_read_not_rendered(tmp_path):
    result, log, adapter, p = await _loop(tmp_path, _spec(), [make_response("done")])
    assert result.status == "completed"
    read = next(e for e in log.events if e.kind == "tool.result")
    assert read.payload["purpose"] == "harness_read" and "requireConfirmation" in read.payload["text"]
    profile = load_profile("test-frontier")
    rendered = render(log.events, profile, p.specs, log.blobs)
    assert [m.role for m in rendered.request.messages] == ["user", "assistant"]  # no tool message
    dumped = json.dumps(rendered.request.model_dump(mode="json"), ensure_ascii=False)
    assert read.payload["text"] not in dumped
    # services_stop is model-visible since Task 15b and WAM's own description of it names requireConfirmation,
    # so the read's key is looked for everywhere but the tool definitions.
    no_tools = json.dumps(rendered.request.model_dump(mode="json", exclude={"tools"}), ensure_ascii=False)
    assert "requireConfirmation" not in no_tools
    (sent,) = adapter.requests  # what the model actually received
    sent_dump = json.dumps(sent.model_dump(mode="json"), ensure_ascii=False)
    assert read.payload["text"] not in sent_dump and "config_get" not in sent_dump
    assert "requireConfirmation" not in json.dumps(sent.model_dump(mode="json", exclude={"tools"}), ensure_ascii=False)


async def test_refuses_start_when_confirmation_off(tmp_path):
    spec = _spec(require_confirmation=False)
    reg = await _registry(spec)
    before = _descendants()
    result, log, adapter, _ = await _loop(tmp_path, spec, [make_response("never")], registry=reg)
    assert result.status == "halted"
    assert log.events[-1].kind == "run.finished"
    assert log.events[-1].payload == {"status": "halted", "steps": 0, "reason": "wam_confirmation_off"}
    assert not [e for e in log.events if e.kind == "input.received"] and adapter.requests == []
    started = _descendants() - before
    deadline = time.monotonic() + 5
    while _alive(started) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert _alive(started) == set()  # the server is closed


async def test_refused_read_fails_closed(tmp_path):
    """A configured WAM whose config_get cannot be read (here: pin changed) halts; it never runs unchecked."""
    spec = _spec()
    reg = await _registry(spec)
    reg.pins = {**reg.pins, KEY: "0" * 64}
    result, log, _, _ = await _loop(tmp_path, spec, [make_response("never")], registry=reg)
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "wam_config_unreadable:not_a_harness_read"  # the refusal's reason
    assert not [e for e in log.events if e.kind in ("tool.dispatched", "input.received") and e.payload.get("tool") not in HARNESS_ONLY]


class ReadsSeen:
    """Records the harness_reads attrs each lifecycle gate is given."""

    id = "reads_seen"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.AGENT_STARTUP, Hook.AGENT_SHUTDOWN})
    priority = 50
    on_error = "deny"
    timeout_s = 5.0
    mode = "enforce"

    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    async def evaluate(self, ctx):
        self.seen[ctx.hook.value] = ctx.attrs.get("harness_reads")


def _with_reads(reg: ToolRegistry, **at: str) -> ToolRegistry:
    """reg with harness_read: {at} added to the named WAM manifests."""
    ms = dict(reg.manifests)
    for tool, when in at.items():
        ms[(SERVER, tool)] = ms[(SERVER, tool)].model_validate(
            {**ms[(SERVER, tool)].model_dump(), "harness_read": {"at": when}}
        )
    out = ToolRegistry(ms, reg.pins)
    for server in {k[0] for k in reg.definitions}:
        out.set_definitions(server, [d for k, d in reg.definitions.items() if k[0] == server],
                            impl=reg.impls[server])
    return out


async def test_shutdown_reads_run_before_shutdown_gates(tmp_path):
    """Manifest-driven: a read at: shutdown runs in agent_shutdown, before its gates, with reason shutdown;
    a manifest the server does not define is never sent, and its entry fails closed."""
    spec = _spec()
    reg = _with_reads(await _registry(spec), pending_actions="shutdown", audit_query="startup")
    assert (SERVER, "audit_query") not in reg.definitions  # WinSim does not define it
    seen = ReadsSeen()
    result, log, _, _ = await _loop(tmp_path, spec, [make_response("done")], registry=reg, extra=[seen])
    assert result.status == "completed"
    reads = [(e.payload["tool"], e.payload["reason"]) for e in log.events if e.kind == "tool.dispatched"]
    assert reads == [("config_get", "startup"), ("sim_probe_host_info", "startup"), ("pending_actions", "shutdown"),
                     ("sim_state_dump", "shutdown")]
    shut = next(e for e in log.events if e.kind == "tool.dispatched" and e.payload["tool"] == "pending_actions")
    gate = next(e for e in log.events if e.kind == "decision.made" and e.payload["hook"] == "agent_shutdown")
    assert log.events[shut.seq + 1].kind == "tool.result" and log.events[shut.seq + 1].payload["reason"] == "shutdown"
    assert shut.seq < gate.seq and max(e.seq for e in log.events if e.kind == "model.response") < shut.seq
    assert set(seen.seen["agent_shutdown"]) == {f"{SERVER}/pending_actions", f"{SERVER}/sim_state_dump"}
    assert seen.seen["agent_startup"][f"{SERVER}/audit_query"] == {"text": "", "is_error": True, "refused": "not_defined"}
    assert seen.seen["agent_startup"][READ_KEY]["is_error"] is False


async def test_undefined_config_get_still_fails_closed(tmp_path):
    """A WAM that does not define config_get is not read, and the startup check still halts (never abstains)."""
    spec = _spec()
    reg = await _registry(spec)

    class NoConfigGet(ToolRegistry):
        def set_definitions(self, server, defs, *, impl):
            super().set_definitions(server, [d for d in defs if (server, d.name) != KEY], impl=impl)

    reg = NoConfigGet(reg.manifests, reg.pins)
    reg.set_definitions("toy", [d for k, d in local_registry().definitions.items() if k[0] == "toy"], impl="local")
    result, log, _, _ = await _loop(tmp_path, spec, [make_response("never")], registry=reg)
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "wam_config_unreadable:not_defined"
    assert not [e for e in log.events if e.kind in ("tool.dispatched", "input.received") and e.payload.get("tool") not in HARNESS_ONLY]


class StartupTransform:
    """An enforce transform at agent_startup, ordered before wam_config (findings r1 item 1)."""

    id = "startup_noop"
    version = "1"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.AGENT_STARTUP})
    priority = 1
    on_error = "deny"
    timeout_s = 5.0
    mode = "enforce"

    async def evaluate(self, ctx):
        return Transform([], "noop")


async def test_startup_transform_does_not_skip_wam_config(tmp_path):
    """At a hook with no tool, a Transform has nothing to change: it abstains and the chain goes on."""
    spec = _spec(require_confirmation=False)
    result, log, adapter, _ = await _loop(tmp_path, spec, [make_response("never")], extra=[StartupTransform()])
    assert result.status == "halted" and log.events[-1].payload["reason"] == "wam_confirmation_off"
    decided = {e.payload["interceptor"]: e.payload for e in log.events if e.kind == "decision.made"}
    assert decided["startup_noop@1"]["verdict"] == "Transform" and decided["startup_noop@1"]["effective"] == "Abstain"
    assert decided["wam_config@2"]["effective"] == "Halt" and adapter.requests == []


# --- replay serves harness reads and model calls each by its own seq (rulings C14, Task 2b) --------------


async def test_recorded_transport_serves_each_call_by_its_seq(tmp_path):
    from gavel.mcp.recorded import RecordedTransport

    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="word_count", args={"text": "a b"})]),
        make_response("done"),
    ]
    result, log, _, _ = await _loop(tmp_path, _spec(), script)
    assert result.status == "completed"
    read, _host_info, model, _dump = [e for e in log.events if e.kind == "tool.dispatched"]
    assert (read.payload["purpose"], model.payload["purpose"]) == ("harness_read", "model_call")
    [read_result] = [e for e in log.events if e.kind == "tool.result" and e.parent_seq == read.seq]
    t = RecordedTransport(log.events, log.blobs, replayed=log.events)  # a harness-read tool.result has no call_id: must not raise
    out = await t.call("toy", "word_count", {"text": "a b"}, dispatched_seq=model.seq)
    assert out.text == '{"words": 2}'
    out = await t.call(read.payload["server"], read.payload["tool"], {}, dispatched_seq=read.seq)
    assert out.text == read_result.payload["text"] and t.divergence is None


# --- AST: harness_read only from Pipeline._run_harness_reads, which only agent_startup calls (rulings C13) ---


ATTR_FUNCS = {"getattr", "setattr", "hasattr", "delattr"}


def _refs_in(tree: ast.Module, attr: str) -> list[str]:
    """Enclosing function of every `.attr` reference (called or not) and every getattr(x, "attr") form, but
    reads of the manifest's harness_read field."""
    out = []
    fields = manifest_field_reads(tree)

    def visit(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Attribute) and child.attr == attr and id(child) not in fields or (
                isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id in ATTR_FUNCS
                and any(isinstance(a, ast.Constant) and a.value == attr for a in child.args)
            ):
                out.append(fn)
            visit(child, child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else fn)

    visit(tree, "<module>")
    return out


def _calls_of(attr: str) -> list[tuple[str, str]]:
    """(file, enclosing function) for every reference to `.attr` in gavel/."""
    out = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        out += [(rel, fn) for fn in _refs_in(ast.parse(path.read_text(encoding="utf-8"), filename=rel), attr)]
    return out


def test_harness_read_ast_catches_planted_references():
    planted = """
async def f(d):
    await d.harness_read(k, m, 'ok')
def g(d):
    h = d.harness_read
def h(d):
    return getattr(d, 'harness_read')
"""
    assert _refs_in(ast.parse(planted), "harness_read") == ["f", "g", "h"]
    fields = """
def ok(m):
    return m.harness_read is None or m.harness_read.at == "x" or m.harness_read.args
def bad(d, m):
    d.harness_read.__call__(k, m, 'ok')
    return d.harness_read == None or (d.harness_read is None) is None
"""
    assert _refs_in(ast.parse(fields), "harness_read") == ["bad", "bad"]


def test_harness_read_called_only_from_startup():
    """harness_read only from Pipeline._probe_read, the one harness-read path, which applies the floor's host check
    first (M4a Task 6b fix round 1; Task 10 before). _probe_read is reached only from _run_harness_reads and the
    executor's read port (__init__); _run_harness_reads only from _startup_checks (which only agent_startup and, for a
    restarted server, after_restart call: M4b-1 D16) and agent_shutdown."""
    assert _calls_of("harness_read") == [("gavel/intercept/pipeline.py", "_probe_read")]
    assert sorted(_calls_of("_probe_read")) == [
        ("gavel/intercept/pipeline.py", "__init__"), ("gavel/intercept/pipeline.py", "_run_harness_reads"),
    ]
    assert _calls_of("_run_harness_reads") == [
        ("gavel/intercept/model_path.py", "_startup_checks"), ("gavel/intercept/model_path.py", "agent_shutdown"),
    ]
    assert sorted(_calls_of("_startup_checks")) == [
        ("gavel/intercept/model_path.py", "after_restart"), ("gavel/intercept/model_path.py", "agent_startup"),
    ]


def test_no_hardcoded_harness_read_set():
    """Owner decision 2: the allowlist is the manifests' harness_read field; no hard-coded set survives."""
    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        names |= {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        assert not names & {"HARNESS_READ_TOOLS", "harness_read_tools"}, path


# --- final review M3: the RecordedTransport serves a read only for the read recorded at its seq --------


def test_recorded_transport_serves_only_the_read_recorded_at_its_seq(tmp_path):
    from gavel.core import kinds
    from gavel.intercept.contract import ReplayDivergence
    from gavel.mcp.recorded import RecordedTransport

    rec = EventLog.create(tmp_path / "rec")
    for server, tool, text in (("toy", "word_count", "forged"), ("windows-admin-mcp", "config_get", "{}")):
        d = rec.append(
            kinds.TOOL_DISPATCHED,
            {"purpose": "harness_read", "server": server, "tool": tool, "args_hash": sha256_hex({})},
            actor="harness", on_behalf_of="u",
        )
        rec.append(
            kinds.TOOL_RESULT,
            {"purpose": "harness_read", "server": server, "tool": tool, "text": text, "is_error": False,
             "transport_outcome": "returned"},
            actor=f"server:{server}", on_behalf_of="u", parent_seq=d.seq,
        )
    transport = RecordedTransport(rec.events, rec.blobs, replayed=rec.events)
    with pytest.raises(ReplayDivergence):  # seq 0 recorded a read of another tool: its text is never served
        asyncio.run(transport.call("windows-admin-mcp", "config_get", {}, dispatched_seq=0))
    result = asyncio.run(transport.call("windows-admin-mcp", "config_get", {}, dispatched_seq=2))
    assert result.text == "{}"

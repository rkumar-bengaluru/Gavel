"""Harness reads and the WAM startup check (Task 12): config_get through the Dispatcher, never model-visible."""

from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path

import pytest
from conftest import FakeAdapter, RecordingTransport, ScriptedApprovalPort, make_response
from test_mcp_dispatch import _alive, _descendants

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
from gavel.mcp.dispatch import HARNESS_READ_TOOLS, Dispatcher, RoutingTransport
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, TOOLS, local_registry
from gavel.tools.manifest import ServerPin, ToolManifest, load_manifests
from gavel.tools.registry import ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec, winsim_spec

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "gavel"
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
SERVER = "windows-admin-mcp"
KEY = (SERVER, "config_get")
READ_KEY = "windows-admin-mcp/config_get"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
HIDDEN_READ = ToolManifest(tool="config_get", server=SERVER, category="safety", model_visible=False, risk="read")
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
    }
    assert dispatched.step_id is None and dispatched.approval_id is None
    assert result.kind == "tool.result" and result.actor == f"server:{SERVER}"
    assert result.parent_seq == dispatched.seq and "call_id" not in result.payload
    assert result.payload == {
        "purpose": "harness_read", "server": SERVER, "tool": "config_get", "text": r.text, "is_error": False,
        "transport_outcome": "returned",
    }


async def test_harness_read_only_allows_listed_keys(tmp_path):
    assert HARNESS_READ_TOOLS == frozenset({KEY})
    d, t, log = _dispatcher(tmp_path)
    for key in [(SERVER, "pending_actions"), (SERVER, "confirm_action"), ("toy", "config_get"),
                (SERVER, "cancel_action"), (SERVER, "config_reload")]:
        m = HIDDEN_READ.model_copy(update={"server": key[0], "tool": key[1]})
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
    for key, m in [
        ((SERVER, "services_stop"), HIDDEN_READ.model_copy(update={"tool": "services_stop"})),
        ((SERVER, "services_start"), HIDDEN_READ.model_copy(update={"tool": "services_start"})),
        ((SERVER, "services_stop"), HIDDEN_READ),  # manifest/key mismatch
        (KEY, HIDDEN_READ.model_copy(update={"tool": "services_stop"})),  # listed key, another tool's manifest
        (KEY, HIDDEN_READ.model_copy(update={"server": "toy"})),
        (("toy", "word_count"), HIDDEN_READ.model_copy(update={"server": "toy", "tool": "word_count"})),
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


def test_config_get_manifest_shipped():
    m = load_manifests(MANIFEST_ROOT)[KEY]
    assert (m.tool, m.server, m.category, m.model_visible, m.risk) == ("config_get", SERVER, "safety", False, "read")
    assert m.server_pin == ServerPin(package="windows-admin-mcp@1.1.0", commit="35b2c93")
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
    base = required_interceptors(reg, Budgets(tokens=10), BudgetState())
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
    ics = [i for i in required_interceptors(reg, Budgets(tokens=10**6), BudgetState()) if i.id != "wam_config"]
    log = EventLog.create(tmp_path / "run")
    p = Pipeline(ics, log, PRINCIPAL, ScriptedApprovalPort([]), registry=reg, servers=[spec])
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
    profile = load_profile("qwen3-8b")
    reg = registry or await _registry(spec)
    state = BudgetState()
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, script)
    p = Pipeline(
        [*extra, *required_interceptors(reg, Budgets(tokens=profile.token_budget), state)], log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=adapter,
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
    gate = next(e for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "wam_config@1")
    assert gate.payload["hook"] == "agent_startup" and gate.payload["verdict"] == "Abstain"
    assert gate.seq > i_disp + 1 and gate.seq < kinds_.index("input.received")
    res = log.events[i_disp + 1]
    assert res.payload["purpose"] == "harness_read" and res.payload["tool"] == "config_get"
    assert json.loads(res.payload["text"])["safety"]["requireConfirmation"] is True
    assert [e.payload["purpose"] for e in log.events if e.kind == "tool.dispatched"] == ["harness_read"]


async def test_harness_read_not_rendered(tmp_path):
    result, log, adapter, p = await _loop(tmp_path, _spec(), [make_response("done")])
    assert result.status == "completed"
    read = next(e for e in log.events if e.kind == "tool.result")
    assert read.payload["purpose"] == "harness_read" and "requireConfirmation" in read.payload["text"]
    profile = load_profile("qwen3-8b")
    rendered = render(log.events, profile, p.specs, log.blobs)
    assert [m.role for m in rendered.request.messages] == ["user", "assistant"]  # no tool message
    dumped = json.dumps(rendered.request.model_dump(mode="json"), ensure_ascii=False)
    assert "requireConfirmation" not in dumped and read.payload["text"] not in dumped
    (sent,) = adapter.requests  # what the model actually received
    sent_dump = json.dumps(sent.model_dump(mode="json"), ensure_ascii=False)
    assert "requireConfirmation" not in sent_dump and "config_get" not in sent_dump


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
    assert not [e for e in log.events if e.kind in ("tool.dispatched", "input.received")]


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
    assert decided["wam_config@1"]["effective"] == "Halt" and adapter.requests == []


# --- replay serves harness reads and model calls each by its own seq (rulings C14, Task 2b) --------------


async def test_recorded_transport_serves_each_call_by_its_seq(tmp_path):
    from gavel.mcp.recorded import RecordedTransport

    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="word_count", args={"text": "a b"})]),
        make_response("done"),
    ]
    result, log, _, _ = await _loop(tmp_path, _spec(), script)
    assert result.status == "completed"
    read, model = [e for e in log.events if e.kind == "tool.dispatched"]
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
    """Enclosing function of every `.attr` reference (called or not) and every getattr(x, "attr") form."""
    out = []

    def visit(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Attribute) and child.attr == attr or (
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


def test_harness_read_called_only_from_startup():
    assert _calls_of("harness_read") == [("gavel/intercept/pipeline.py", "_run_harness_reads")]
    assert _calls_of("_run_harness_reads") == [("gavel/intercept/model_path.py", "agent_startup")]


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

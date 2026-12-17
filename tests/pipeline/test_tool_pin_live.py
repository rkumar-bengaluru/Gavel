"""Tool pinning over the live tools/list (Task 13): committed pin files, list_changed applied at batch start."""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml
from conftest import FakeAdapter, RecordingTransport, ScriptedApprovalPort, make_response

from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.core.loop import run
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, TOOLS, local_registry
from gavel.tools.manifest import ArgPolicy, ServerPin, load_manifests
from gavel.tools.pins import load_pinned_definitions, load_pins
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec, winsim_spec
from gavel.tools.wam import WAM_PIN

ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
SERVER = "windows-admin-mcp"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
NO_HANG_S = 30.0
PROFILE = "test-frontier"


def _spec(scenario: Path = BASIC) -> ServerSpec:
    return winsim_spec(scenario, 7, time_scale=0)


def _changing_scenario(tmp_path: Path) -> Path:
    """basic.yaml plus a services_get description change after WinSim's 2nd call (config_get is the 1st)."""
    doc = yaml.safe_load(BASIC.read_text(encoding="utf-8"))
    doc["definition_changes"] = [{"after_calls": 2, "tool": "services_get", "description": "changed"}]
    path = tmp_path / "changing.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


async def _loop(run_dir: Path, spec: ServerSpec, script: list, registry: ToolRegistry | None = None):
    """A scripted run recorded the way `gavel run` records it, so replay_exact can read it."""
    profile = load_profile(PROFILE)
    reg = registry if registry is not None else local_registry([spec])
    state = BudgetState()
    log = EventLog.create(run_dir, run_dir.name)
    adapter = FakeAdapter(profile, script)
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=adapter,
        executor=ex,
    )
    try:
        result = await asyncio.wait_for(
            run("services", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE}),
            NO_HANG_S,
        )
    finally:
        log.close()
    return result, log, adapter


def _decisions(log: EventLog, tool: str) -> dict[str, dict]:
    return {
        e.payload["interceptor"]: e.payload
        for e in log.events
        if e.kind == kinds.DECISION_MADE and e.payload["hook"] == "pre_tool_call" and e.payload["tool"] == tool
    }


def _offered(log: EventLog, step_id: str) -> list[str]:
    """The tool names in that step's model.request blob (context.rendered has no tool list)."""
    ev = next(e for e in log.events if e.kind == kinds.MODEL_REQUEST and e.step_id == step_id)
    return [t["name"] for t in log.blobs.get_json(ev.blobs["request"])["tools"]]


def _model_calls(log: EventLog) -> list[str]:
    return [e.payload["tool"] for e in log.events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("purpose") == "model_call"]


# --- shipped manifests and pins -----------------------------------------------------------------------


def test_services_read_manifests_shipped():
    ms = load_manifests(MANIFEST_ROOT)
    for tool in ("services_list", "services_get"):
        m = ms[(SERVER, tool)]
        assert (m.server, m.category, m.risk, m.model_visible) == (SERVER, "services", "read", True)
        policy = {"name": ArgPolicy(inventory="service")} if tool == "services_get" else {}  # D13 (P19)
        assert (m.idempotent, m.retry_safe, m.args_policy) == (True, "idempotent", policy)
        assert m.server_pin == ServerPin(package="windows-admin-mcp@1.1.0", commit=WAM_PIN.commit[:7])


async def test_committed_pins_match_winsim():
    """The guard that keeps gavel/pins/ in sync with WinSim's tools/list and the toy tools. `gavel tools pin --impl
    winsim` lists the full catalogue (M6 D18, P10), a superset of the services-mode listing."""
    live = await Pipeline.list_definitions(winsim_spec(BASIC, 7, time_scale=0, catalogue="full"))
    assert load_pins(SERVER, "winsim") == pins_from_definitions(live)
    # the 17 of services mode (sim_probe_host_info: M4b-1 D25; sim_probe_svc_inventory: M6 D13) and 20 catalogue tools
    assert len(live) == 37 and (SERVER, "sim_probe_svc_inventory") in {(d.server, d.name) for d in live}
    services = await Pipeline.list_definitions(_spec())
    assert len(services) == 17 and all(d in live for d in services)
    toy = [ToolDefinition.from_spec("toy", spec) for spec, _ in TOOLS.values()]
    assert load_pins("toy", "local") == pins_from_definitions(toy)
    assert load_pinned_definitions(SERVER, "winsim") == {(d.server, d.name): d for d in live}  # the stored definitions too
    assert load_pinned_definitions("toy", "local") == {(d.server, d.name): d for d in toy}


def test_registry_pins_come_from_files():
    reg = local_registry([_spec()])
    assert reg.pins == load_pins("toy", "local") | load_pins(SERVER, "winsim")
    assert local_registry().pins == load_pins("toy", "local")


# --- pinned, unpinned, changed --------------------------------------------------------------------------


async def test_pinned_tools_allowed(tmp_path):
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response("done"),
    ]
    result, log, _ = await _loop(tmp_path / "r1", _spec(), script)
    assert result.status == "completed"
    assert {"services_list", "services_get", "word_count"} <= set(_offered(log, "step-1"))
    d = _decisions(log, "services_list")
    assert {d[g]["effective"] for g in ("manifest_gate@1", "tool_pin@1", "arg_validate@2")} == {"Abstain"}
    assert _model_calls(log) == ["services_list"]
    res = next(e for e in log.events if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose") == "model_call")
    assert res.actor == f"server:{SERVER}" and res.payload["is_error"] is False
    listed = [e for e in log.events if e.kind == kinds.TOOLS_LISTED]
    assert [e.payload["server"] for e in listed] == ["toy", SERVER]  # startup only: nothing changed
    assert {t["pin_status"] for e in listed for t in e.payload["tools"]} == {"ok"}


async def test_unpinned_tool_hidden_and_denied(tmp_path):
    spec = _spec()
    reg = local_registry([spec])
    reg.pins = {k: v for k, v in reg.pins.items() if k != (SERVER, "services_get")}
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_get", args={"name": "Spooler"})]),
        make_response("done"),
    ]
    result, log, _ = await _loop(tmp_path / "r1", spec, script, registry=reg)
    assert result.status == "completed"
    assert "services_get" not in _offered(log, "step-1") and "services_list" in _offered(log, "step-1")
    win = next(e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER)
    status = {t["name"]: t["pin_status"] for t in win.payload["tools"]}
    assert status["services_get"] == "unpinned" and status["services_list"] == "ok"
    d = _decisions(log, "services_get")
    # the structural floor refuses a non-ok pin before any gate runs (decision 6)
    assert d["pipeline_floor@1"]["verdict"] == "Deny" and d["pipeline_floor@1"]["reason"] == "tool_definition_changed"
    assert "tool_pin@1" not in d
    assert _model_calls(log) == []


async def _changed_run(run_dir: Path, scenario: Path):
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response(tool_calls=[ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})]),
        make_response("done"),
    ]
    return await _loop(run_dir, _spec(scenario), script)


async def test_list_changed_mid_run_denies(tmp_path):
    result, log, adapter = await _changed_run(tmp_path / "r1", _changing_scenario(tmp_path))
    assert result.status == "completed" and len(adapter.requests) == 3
    win = [e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER]
    assert len(win) == 2
    startup, relisted = win
    assert startup.step_id is None and relisted.step_id == "step-2"
    assert {t["name"]: t["pin_status"] for t in relisted.payload["tools"]}["services_get"] == "changed"
    assert {t["pin_status"] for t in relisted.payload["tools"] if t["name"] != "services_get"} == {"ok"}
    assert relisted.payload["impl"] == "winsim" and relisted.payload["clashes"] == []
    defs = {d["name"]: d for d in log.blobs.get_json(relisted.blobs["definitions"])}
    assert defs["services_get"]["description"] == "changed"
    # Applied at the start of step-2's batch, before any of its gates ran.
    first_gate = next(
        e for e in log.events if e.kind == kinds.DECISION_MADE and e.step_id == "step-2" and e.payload["hook"] == "pre_tool_call"
    )
    assert relisted.seq < first_gate.seq
    d = _decisions(log, "services_get")
    assert d["pipeline_floor@1"]["verdict"] == "Deny" and d["pipeline_floor@1"]["reason"] == "tool_definition_changed"
    assert _model_calls(log) == ["services_list"]
    assert "services_get" in _offered(log, "step-2")  # offered before the change was applied
    assert "services_get" not in _offered(log, "step-3") and "services_list" in _offered(log, "step-3")
    assert "services_get" not in [t.name for t in adapter.requests[2].tools]


async def test_replay_applies_recorded_tools_listed_without_transport(tmp_path):
    """In replay, the recorded mid-run tools.listed for this step is applied and re-written; nothing is listed."""
    scenario = _changing_scenario(tmp_path)
    _, rec, _ = await _changed_run(tmp_path / "r1", scenario)
    spec = _spec(scenario)
    reg = local_registry([spec])
    reg.set_definitions(SERVER, [ToolDefinition(**d) for d in _startup_defs(rec)], impl="winsim")
    log = EventLog.create(tmp_path / "replay")
    # arg_validate enforces services_get's `inventory`, as in the recorded run (M6 D13; else D26 lists it unenforced)
    p = Pipeline([ArgValidate(reg)], log, PRINCIPAL, None, "replay", registry=reg, servers=[spec], recorded=rec.events,
                 recorded_blobs=rec.blobs)
    assert await p.tool_batch([], step_id="step-1") == []
    assert log.events == []  # no recorded change for step-1
    assert reg.pin_status((SERVER, "services_get")) == "ok"
    await p.tool_batch([], step_id="step-2")
    (ev,) = log.events
    recorded = next(e for e in rec.events if e.kind == kinds.TOOLS_LISTED and e.step_id == "step-2")
    assert (ev.kind, ev.step_id, ev.payload, ev.blobs) == (kinds.TOOLS_LISTED, "step-2", recorded.payload, recorded.blobs)
    assert reg.pin_status((SERVER, "services_get")) == "changed"
    assert "services_get" not in reg.visible()
    log.close()


def _startup_defs(log: EventLog) -> list[dict]:
    ev = next(e for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload["server"] == SERVER)
    return log.blobs.get_json(ev.blobs["definitions"])


async def test_list_changed_run_replays_equal(tmp_path):
    from gavel.replay.exact import replay_exact

    result, rec, _ = await _changed_run(tmp_path / "01JREC0000000000000000000A", _changing_scenario(tmp_path))
    assert result.status == "completed"
    report = await asyncio.to_thread(replay_exact, tmp_path / rec.run_id, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_relist_failure_hides_the_server_tools(tmp_path):
    """A dirty server that cannot be re-listed loses its definitions (fail closed), and that is logged."""
    reg = local_registry([_spec()])
    reg.set_definitions(SERVER, await Pipeline.list_definitions(_spec()), impl="winsim")
    assert "services_list" in reg.visible()
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**6), BudgetState(), ex), log, PRINCIPAL,
                 ScriptedApprovalPort([]), transport=t, registry=reg, executor=ex)
    p.tool_lists.mark(SERVER)  # heard list_changed, but this pipeline never opened the server
    (r,) = await p.tool_batch([ToolCallReq(id="c1", name="services_list", args={})], step_id="step-1")
    ev = log.events[0]
    assert ev.kind == kinds.TOOLS_LISTED and ev.step_id == "step-1"
    assert ev.payload["server"] == SERVER and ev.payload["tools"] == [] and "exited" in ev.payload["error"]
    assert r.is_error and r.text.startswith("Tool 'services_list' is not available.")
    assert "services_list" not in reg.visible() and t.calls == []
    await p.tool_batch([], step_id="step-2")
    assert len(log.events) == len([e for e in log.events if e.step_id == "step-1"])  # the dirty set was cleared
    log.close()


# --- fix round 1: a change heard mid-batch, missing pin files, an extra tool on re-list -------------------


def _write_first_registry(spec: ServerSpec, artifacts: bool = False) -> ToolRegistry:
    """services_list as a reversible risk write (in memory), so the batch is sequential and its order deterministic.
    It has no settle spec: its entry stays open with response ledger_receipt (no halt; Task 13a)."""
    reg = local_registry([spec], artifacts=artifacts)
    k = (SERVER, "services_list")
    reg.manifests[k] = reg.manifests[k].model_copy(update={"risk": "write", "reversibility": "inverse_op"})
    return reg


BATCH_SCRIPT = [
    make_response(tool_calls=[
        ToolCallReq(id="c1", name="services_list", args={"status": "Running"}),
        ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"}),
    ]),
    make_response("done"),
]


async def _mid_batch_run(run_dir: Path, scenario: Path):
    spec = _spec(scenario)
    return await _loop(run_dir, spec, list(BATCH_SCRIPT), registry=_write_first_registry(spec))


async def test_change_heard_mid_batch_refuses_later_call(tmp_path):
    """Call 1 makes WinSim announce list_changed; call 2 of the same (sequential) batch never reaches it."""
    result, log, _ = await _mid_batch_run(tmp_path / "r1", _changing_scenario(tmp_path))
    # The reversible write has no settle spec: its entry stays open (ledger_receipt, no halt) and the Ledger gate
    # stops the "done" claim (Task 12b, design 6.8; Task 13a).
    assert result.status == "halted" and log.events[-1].payload["reason"] == "unknown_outcomes_open"
    assert _model_calls(log) == ["services_list"]
    refusal = [e for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "tool_list@1"]
    assert len(refusal) == 1 and refusal[0].step_id == "step-1"
    assert refusal[0].payload["tool"] == "services_get" and refusal[0].payload["reason"] == "tool_list_changed"
    assert refusal[0].payload["effective"] == "Deny"
    res = {e.payload["call_id"]: e for e in log.events if e.kind == kinds.TOOL_RESULT and "call_id" in e.payload}
    assert res["c2"].payload["text"] == "error: tool_list_changed" and res["c2"].payload["is_error"] is True
    assert res["c2"].payload["origin"] == "harness" and res["c1"].payload["origin"] == "dispatched"


async def test_replay_reproduces_tool_list_refusal(tmp_path, monkeypatch):
    """Replay has no notifications: the recorded refusal is served again, at the same call, from the log, and
    the call before it reaches the real Dispatcher and the RecordedTransport, never WinSim."""
    from gavel.mcp.recorded import RecordedTransport
    from gavel.replay.exact import replay_exact

    _, rec, _ = await _mid_batch_run(tmp_path / "01JREC0000000000000000000C", _changing_scenario(tmp_path))
    monkeypatch.setattr("gavel.replay.exact.local_registry", lambda servers=(), artifacts=False: _write_first_registry(servers[0], artifacts))
    served = []
    real = RecordedTransport.call

    async def spy(self, server, name, args, *, dispatched_seq, timeout_s=None):
        served.append((server, name))
        return await real(self, server, name, args, dispatched_seq=dispatched_seq, timeout_s=timeout_s)

    monkeypatch.setattr(RecordedTransport, "call", spy)
    report = await asyncio.to_thread(replay_exact, tmp_path / rec.run_id, tmp_path / "replay")
    assert report.equal, report.first_diff
    assert (SERVER, "services_list") in served and (SERVER, "services_get") not in served
    replayed, _ = read_events(tmp_path / "replay" / "events.jsonl")
    want = [e for e in rec.events if e.step_id == "step-1" and e.kind in (kinds.DECISION_MADE, kinds.TOOL_DISPATCHED)]
    got = [e for e in replayed if e.step_id == "step-1" and e.kind in (kinds.DECISION_MADE, kinds.TOOL_DISPATCHED)]
    strip = ("latency_ms",)
    assert [(e.kind, {k: v for k, v in e.payload.items() if k not in strip}) for e in got] == [
        (e.kind, {k: v for k, v in e.payload.items() if k not in strip}) for e in want
    ]


async def test_mid_batch_refusal_run_replays_equal(tmp_path, monkeypatch):
    from gavel.replay.exact import replay_exact

    result, rec, _ = await _mid_batch_run(tmp_path / "01JREC0000000000000000000B", _changing_scenario(tmp_path))
    # The reversible write has no settle spec: its entry stays open (ledger_receipt, no halt) and the Ledger gate
    # stops the "done" claim (Task 12b, design 6.8; Task 13a).
    assert result.status == "halted" and rec.events[-1].payload["reason"] == "unknown_outcomes_open"
    # Recorded with services_list as risk write (an in-memory bundle): the replay loads that same bundle.
    monkeypatch.setattr("gavel.replay.exact.local_registry", lambda servers=(), artifacts=False: _write_first_registry(servers[0], artifacts))
    report = await asyncio.to_thread(replay_exact, tmp_path / rec.run_id, tmp_path / "replay")
    assert report.equal, report.first_diff


def test_replay_never_invents_a_refusal():
    """Without a recorded refusal, replay refuses nothing, whatever was marked; live refuses a dirty server."""
    from gavel.intercept.tool_lists import ToolLists

    async def never(server):
        raise AssertionError("no listing")

    tl = ToolLists(never, recorded=[])
    tl.mark(SERVER)
    assert tl.refuses(SERVER, "step-1", "c1", replay=True) is False
    assert tl.refuses(SERVER, "step-1", "c1", replay=False) is True
    assert tl.refuses("toy", "step-1", "c1", replay=False) is False


def test_replay_refusal_matches_the_call_id(tmp_path):
    """Carry 4: two calls with the same tool and args (a human edit can make them so) are told apart by
    call_id, so replay refuses exactly the call the recording refused, never its twin."""
    from gavel.intercept.tool_lists import ToolLists

    async def never(server):
        raise AssertionError("no listing")

    log = EventLog.create(tmp_path / "rec")
    deny = {"interceptor": "tool_list@1", "hook": "pre_tool_call", "verdict": "Deny", "reason": "tool_list_changed",
            "latency_ms": 0, "mode": "enforce", "effective": "Deny", "args_hash": "h", "tool": "services_get", "call_id": "c2"}
    log.append(kinds.DECISION_MADE, deny, actor="harness", on_behalf_of="u", step_id="step-1")
    for cid, text in (("c1", "{}"), ("c2", "error: tool_list_changed")):
        log.append(kinds.TOOL_RESULT, {"call_id": cid, "name": "services_get", "text": text, "is_error": cid == "c2",
                                       "origin": "dispatched" if cid == "c1" else "harness", "purpose": "model_call",
                                       "transport_outcome": None}, actor="harness", on_behalf_of="u", step_id="step-1")
    log.close()
    tl = ToolLists(never, recorded=log.events)
    assert tl.refuses(SERVER, "step-1", "c1", replay=True) is False  # same tool and args, but not the refused call
    assert tl.refuses(SERVER, "step-2", "c2", replay=True) is False  # another step
    assert tl.refuses(SERVER, "step-1", "c2", replay=True) is True
    assert tl.refuses(SERVER, "step-1", "c2", replay=True) is False  # each recorded refusal once


def test_missing_pin_file_is_logged():
    """A configured server with no pin file: its tools.listed says why everything of it is hidden."""
    absent = ServerSpec(name=SERVER, impl="absent", executable="", argv=(), package="p", commit=None, launch=())
    reg = local_registry([absent])
    reg.set_definitions(SERVER, [ToolDefinition(SERVER, "services_list", "d", {"type": "object"})], impl="absent")
    payload, _ = reg.listed_server(SERVER)
    assert payload["pins"] == "missing" and payload["tools"][0]["pin_status"] == "unpinned"
    reg = local_registry([_spec()])
    reg.set_definitions(SERVER, [ToolDefinition(SERVER, "services_list", "d", {"type": "object"})], impl="winsim")
    assert "pins" not in reg.listed_server(SERVER)[0]
    assert "pins" not in reg.listed_server("toy")[0]


async def test_relist_with_extra_unpinned_tool(tmp_path):
    """A re-list that adds a tool (even one with a visible manifest) neither offers nor dispatches it."""
    from gavel.intercept.tool_lists import ToolLists
    from gavel.tools.manifest import ToolManifest

    reg = local_registry([_spec()])
    base = [ToolDefinition(SERVER, "services_list", "d", {"type": "object"})]
    extra = ToolDefinition(SERVER, "services_extra", "new", {"type": "object"})
    reg.manifests[(SERVER, "services_extra")] = ToolManifest(
        tool="services_extra", server=SERVER, category="services", model_visible=True, risk="read"
    )
    reg.set_definitions(SERVER, base, impl="winsim")

    async def lister(server):
        return [*base, extra]

    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**6), BudgetState(), ex), log, PRINCIPAL,
                 ScriptedApprovalPort([]), transport=t, registry=reg, executor=ex)
    p.tool_lists = ToolLists(lister)
    p.tool_lists.mark(SERVER)
    (r,) = await p.tool_batch([ToolCallReq(id="c1", name="services_extra", args={})], step_id="step-1")
    listed = next(e for e in log.events if e.kind == kinds.TOOLS_LISTED)
    assert {x["name"]: x["pin_status"] for x in listed.payload["tools"]}["services_extra"] == "unpinned"
    assert "services_extra" not in reg.visible() and "services_extra" not in [s.name for s in p.specs]
    assert r.is_error and t.calls == []
    d = _decisions(log, "services_extra")
    assert d["pipeline_floor@1"]["reason"] == "tool_definition_changed"
    log.close()

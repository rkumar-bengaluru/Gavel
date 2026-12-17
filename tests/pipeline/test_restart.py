"""Restart an unresponsive server at a batch boundary (M4b-1 Task 10; D16, D17, F15, P22).

The hang tests run WinSim as a script server (tests/fakes/hang_winsim.py, impl `test`) on a state file, so the
change it committed before it hung outlives it. Every hang spec sets a short call_timeout_s (P22). The executor
settles on a ManualClock; the only real waits are the call timeouts and the process launches. Nothing here launches
real windows-admin-mcp: the read-only host test serves WAM's pinned definitions from an in-process stub.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import anyio
import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, _alive, _descendants, _parents, make_response
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.ledger import LedgerError, intent_key
from gavel.core.loop import run
from gavel.core.ports import PipelineHalted
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, ToolCall
from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import MAX_RESTARTS, Dispatcher, McpTransport, ServerError
from gavel.mcp.recorded import RecordedTransport
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayApprovalPort, compare_events
from gavel.replay.recorded import RecordedAdapter, recorded_token_clocks
from gavel.tools import local_registry
from gavel.tools.host_mode import WAM_READ_TOOLS
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.registry import ToolRegistry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, winsim_spec
from gavel.windows import host as windows_host

HANG = Path(__file__).resolve().parents[1] / "fakes" / "hang_winsim.py"
WAM = "windows-admin-mcp"
STOP, START = "services_stop", "services_start"
TIMEOUT_S = 1.0  # P22: explicit and short in every hang spec
NO_HANG_S = 60.0
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
APPROVE = ApprovalDecision("approve", "human:p")
PROFILE = load_profile("test-frontier")
STOP_SPOOLER = (STOP, {"name": "Spooler", "force": True})
GET_SPOOLER = ("services_get", {"name": "Spooler"})
RESTARTED = {"restarted": True, "restart_reason": "unresponsive"}


def hang_spec(tmp_path: Path, mode: str = "after", *, confirm_off: Path | None = None) -> ServerSpec:
    argv = (str(HANG), "--marker", str(tmp_path / "hang.marker"), "--hang", mode,
            *(("--confirm-off", str(confirm_off)) if confirm_off is not None else ()), "--",
            "--scenario", str(WINSIM_SCENARIO), "--seed", "7", "--time-scale", "0",
            "--state-file", str(tmp_path / "state.json"))
    return ServerSpec(name=WAM, impl="test", executable=sys.executable, argv=argv, package="tests.fakes.hang_winsim",
                      commit=None, launch=(("fake", "hang_winsim"), ("hang", mode)), call_timeout_s=TIMEOUT_S)


def _registry() -> ToolRegistry:
    """WinSim's pins and the shipped manifests, with services_start and services_stop model-visible."""
    reg = local_registry([winsim_spec(WINSIM_SCENARIO, 7)])
    for t in (STOP, START):
        reg.manifests[(WAM, t)] = reg.manifests[(WAM, t)].model_copy(update={"model_visible": True})
    return reg


class Rig:
    """A Pipeline (required bundle, executor on a ManualClock, every card approved) over the hanging WinSim."""

    def __init__(self, tmp_path: Path, mode: str = "after", *, confirm_off: Path | None = None, script=None,
                 spec: ServerSpec | None = None, registry: ToolRegistry | None = None) -> None:
        self.marker = tmp_path / "hang.marker"
        self.spec = spec if spec is not None else hang_spec(tmp_path, mode, confirm_off=confirm_off)
        self.registry = registry if registry is not None else _registry()
        self.log = EventLog.create(tmp_path / "run")
        self.clock = ManualClock()
        self.executor = InProcessChangeExecutor(self.registry, clock=self.clock)
        self.budgets, self.state = Budgets(tokens=10**9), BudgetState()
        self.pipeline = Pipeline(
            required_interceptors(self.registry, self.budgets, self.state, self.executor), self.log, PRINCIPAL,
            ScriptedApprovalPort([APPROVE] * 20), registry=self.registry, servers=[self.spec], executor=self.executor,
            adapter=FakeAdapter(PROFILE, script or []),
        )
        self.pre = _descendants()

    async def start(self) -> Rig:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": self.pipeline.fingerprint()}}})
        await asyncio.wait_for(self.pipeline.agent_startup(), NO_HANG_S)
        return self

    async def batch(self, *reqs: tuple[str, dict], step: str) -> list:
        calls = [ToolCallReq(id=f"c{n + 1}", name=name, args=dict(args)) for n, (name, args) in enumerate(reqs)]
        return await asyncio.wait_for(self.pipeline.tool_batch(calls, step_id=step), NO_HANG_S)

    def ours(self) -> set[int]:
        return _descendants() - self.pre

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def restarts(self) -> list:
        return [e for e in self.events(kinds.TOOLS_LISTED) if e.payload.get("restarted")]

    def startup_reads(self, tool: str = "config_get") -> list:
        return [e for e in self.events(kinds.TOOL_DISPATCHED) if e.payload.get("purpose") == "harness_read"
                and e.payload.get("reason") == "startup" and e.payload["tool"] == tool]

    def entry(self, call_id: str = "c1"):
        key = next(e.payload["intent_key"] for e in self.events(kinds.LEDGER_OPENED) if e.payload["call_id"] == call_id)
        return self.executor.ledger.entry(key)

    async def seed(self, call_id: str, service: str, *states: str) -> str:
        """An entry on this server walked to the given states (what a live run leaves open at a boundary)."""
        call = ToolCall.from_req(ToolCallReq(id=call_id, name=STOP, args={"name": service}),
                                 self.registry.manifests[(WAM, STOP)])
        key = intent_key(self.log.run_id, STOP, call.args, None)
        await self.executor.ledger.open(key, call)
        for to in states:
            await self.executor.ledger.advance(key, to)  # type: ignore[arg-type]
        return key

    async def close(self) -> None:
        await asyncio.wait_for(self.pipeline.aclose(), NO_HANG_S)
        self.log.close()


async def _hung(r: Rig) -> None:
    """step-1: services_stop Spooler; its confirm_action hangs, times out, and so does the verifier's first read."""
    r.marker.touch()
    (res,) = await r.batch(STOP_SPOOLER, step="step-1")
    assert res.verification == "unknown" and res.response == "ledger_escalate"
    confirm = [e for e in r.events(kinds.TOOL_RESULT) if e.payload.get("step") == "confirm_action"]
    assert [e.payload["transport_outcome"] for e in confirm] == ["timeout"]
    entry = r.entry()
    assert (entry.state, entry.failure_phase) == ("unknown", "mid_mutation")
    assert r.pipeline._mcp.needs_restart() == [WAM]


# --- restart and reconcile ------------------------------------------------------------------------------------


async def test_hang_after_commit_restarts_and_reconciles(tmp_path):
    r = await Rig(tmp_path, "after").start()
    try:
        old = r.ours()
        assert old
        await _hung(r)
        assert r.restarts() == [] and len(r.startup_reads()) == 1
        (got,) = await r.batch(GET_SPOOLER, step="step-2")
        (listed,) = r.restarts()
        assert listed.step_id == "step-2" and {k: listed.payload[k] for k in RESTARTED} == RESTARTED
        assert "error" not in listed.payload and STOP in {t["name"] for t in listed.payload["tools"]}
        reads = r.startup_reads()
        assert len(reads) == 2 and reads[1].seq > listed.seq  # config_get read again (reason startup)
        assert len(r.startup_reads("sim_probe_host_info")) == 2 and r.executor.host_elevated(WAM) is True
        assert not _alive(old)  # the old child is gone
        assert json.loads(got.text)["Status"] == 1  # Stopped: the state file kept the committed stop
        # The verifier reconciles the open entry against the restarted server: verified, late.
        d = r.executor.dispatched_for("step-1", "c1")
        call = ToolCall.from_req(ToolCallReq(id="c1", name=STOP, args=STOP_SPOOLER[1]), r.registry.manifests[(WAM, STOP)])
        finding = await r.executor.verify(call, d, d.snapshot, step_id="step-1")
        assert finding.outcome == "verified"
        entry = r.entry()
        assert (entry.state, entry.late, entry.failure_phase) == ("verified", True, "post_commit_pre_ack")
    finally:
        await r.close()
    assert not _alive(r.ours())


async def test_hang_before_commit_expires_pending(tmp_path):
    """--hang before: nothing ran. A wam_pending entry on the server (WAM held its request) expires with the
    restart; the hung call's own entry (unknown) does not, and Spooler still runs. Task 11 (D19): the batch start
    reads the unknown entry once more and finds Spooler Running, so it closes mismatch and escalates (never rolled
    back)."""
    r = await Rig(tmp_path, "before").start()
    try:
        await _hung(r)
        held = await r.seed("held", "Dhcp", "wam_pending")
        (got,) = await r.batch(GET_SPOOLER, step="step-2")
        assert r.executor.ledger.entry(held).state == "expired"
        assert r.entry().state == "mismatch"
        post = [e.payload for e in r.events(kinds.APPROVAL_REQUESTED) if e.payload.get("kind") == "post_execution"]
        assert post[-1]["response"] == "escalate" and not r.events(kinds.ROLLBACK_STARTED)
        expired = [e for e in r.events(kinds.LEDGER_ADVANCED) if e.payload["to"] == "expired"]
        assert [(e.payload["intent_key"], e.payload["from"]) for e in expired] == [(held, "wam_pending")]
        (listed,) = r.restarts()
        assert listed.seq < expired[0].seq < r.startup_reads()[1].seq  # tools.listed, the expiry, then the reads
        assert json.loads(got.text)["Status"] == 4  # Running: nothing executed
    finally:
        await r.close()


async def test_restart_never_expires_dispatched(tmp_path):
    """C8: a restart expires only requested and wam_pending entries; dispatched and unknown ones stay open, and the
    ledger still refuses dispatched -> expired without WAM's confirm_expired answer. (Task 11, D19: the hung call's
    unknown entry is read once more at step 2's batch start and closes verified, late: reconciled, never expired.)"""
    r = await Rig(tmp_path, "after").start()
    try:
        await _hung(r)
        requested = await r.seed("req", "Dhcp")
        sent = await r.seed("sent", "BITS", "dispatched")
        await r.batch(GET_SPOOLER, step="step-2")
        ledger = r.executor.ledger
        assert ledger.entry(requested).state == "expired"
        assert ledger.entry(sent).state == "dispatched" and (r.entry().state, r.entry().late) == ("verified", True)
        assert not [e for e in r.events(kinds.LEDGER_ADVANCED) if e.payload["intent_key"] == r.entry().intent_key
                    and e.payload["to"] == "expired"]
        with pytest.raises(LedgerError):
            await ledger.advance(sent, "expired")
        assert {e["intent_key"] for e in ledger.report()["unknown"]} >= {sent}
    finally:
        await r.close()


async def test_second_hang_marks_exited(tmp_path):
    r = await Rig(tmp_path, "after").start()
    try:
        await _hung(r)
        await r.batch(GET_SPOOLER, step="step-2")
        assert len(r.restarts()) == MAX_RESTARTS == 1
        r.marker.touch()  # the restarted WinSim hangs on its next confirm too
        (res,) = await r.batch((STOP, {"name": "Dhcp"}), step="step-3")
        assert res.verification == "unknown"
        assert r.pipeline._mcp.exited(WAM) and r.pipeline._mcp.needs_restart() == []
        (got,) = await r.batch(GET_SPOOLER, step="step-4")
        # M6 D13 (P21, R26): the batch's inventory read meets the exited server first, so the read fails closed in
        # ArgValidate (host_error) and is never sent; the exited server answered that harness read itself
        assert got.is_error and got.text.startswith("host_error:LookupError")
        last = [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("tool") == "sim_probe_svc_inventory"][-1]
        assert last["is_error"] and last["text"] == f"error: server '{WAM}' exited"
        assert len(r.restarts()) == 1  # no second restart
        assert not [e for e in r.events(kinds.TOOLS_LISTED) if e.step_id == "step-4"]
    finally:
        await r.close()


async def test_restart_rechecks_wam_config(tmp_path):
    """The restarted server's config_get says confirmation is off: wam_config halts the run (attrs["restart"])."""
    off = tmp_path / "confirm.off"
    r = await Rig(tmp_path, "after", confirm_off=off).start()
    try:
        await _hung(r)
        off.touch()  # the next launch serves requireConfirmation: false
        with pytest.raises(PipelineHalted, match="^wam_confirmation_off$"):
            await r.batch(GET_SPOOLER, step="step-2")
        assert len(r.restarts()) == 1
        halt = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload.get("interceptor") == "wam_config@2"]
        assert halt and halt[-1]["verdict"] == "Halt" and halt[-1]["reason"] == "wam_confirmation_off"
    finally:
        await r.close()


async def test_restart_run_replays_equal(tmp_path):
    """A live run through the loop (hang, restart at step 2), then exact replay: equal, and no process launched."""
    script = [make_response(tool_calls=[ToolCallReq(id="c1", name=STOP, args=STOP_SPOOLER[1])]),
              make_response(tool_calls=[ToolCallReq(id="c2", name="services_get", args=GET_SPOOLER[1])]),
              make_response("done")]
    live = Rig(tmp_path, "after", script=script)
    live.marker.touch()
    result = await asyncio.wait_for(run("stop the spooler", profile=PROFILE, port=live.pipeline, log=live.log,
                                        principal="tester", budgets=live.budgets, budget_state=live.state), 120)
    live.log.close()
    finished = live.log.events[-1].payload  # Task 11 (D19): step 2's batch start reconciles the stop, verified late
    assert result.status == "completed" and finished["ledger"]["unknown"] == [], finished
    assert [e.payload["late"] for e in live.events(kinds.LEDGER_RECONCILED) if e.payload["outcome"] == "verified"] == [
        True]
    assert len(live.restarts()) == 1
    recorded = live.log.events
    registry = _registry()
    executor = ReplayChangeExecutor(registry, recorded)
    approvals = ReplayApprovalPort(recorded)
    mint, check = recorded_token_clocks(recorded)
    log = EventLog.create(tmp_path / "replay")
    budgets, state = Budgets(tokens=10**9), BudgetState()
    p = Pipeline(
        required_interceptors(registry, budgets, state, executor), log, PRINCIPAL, approvals, "replay", clock=mint,
        dispatch_clock=check, registry=registry, servers=[live.spec], recorded=recorded, recorded_blobs=live.log.blobs,
        origin_run_id=live.log.run_id, executor=executor, id_source=approvals.next_id,
        adapter=RecordedAdapter(recorded, live.log.blobs, PROFILE),
    )
    assert isinstance(p._mcp, RecordedTransport)
    before = _descendants()
    await run("stop the spooler", profile=PROFILE, port=p, log=log, principal="tester", budgets=budgets,
              budget_state=state, mode="replay")
    log.close()
    assert _descendants() - before == set()  # no process launched
    assert p.replay_divergence is None, p.replay_divergence
    report = compare_events(recorded, log.events)
    assert report.equal, report.first_diff
    assert [e.payload for e in log.events if e.kind == kinds.TOOLS_LISTED and e.payload.get("restarted")] == [
        e.payload for e in live.restarts()]


# --- F15: what marks a server, what a restart touches, and Lock 4 again ---------------------------------------

SCRIPT_SERVER = r'''
import json, os, sys, time
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        res = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "s", "version": "1"}}
    elif m["method"] == "tools/list":
        res = {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in ("deep", "hang", "pid")]}
    elif m["params"]["name"] == "hang":
        continue  # never answers
    elif m["params"]["name"] == "deep":  # nested past the parser's recursion limit: the client cannot parse it
        deep = "[" * 5000 + "]" * 5000
        sys.stdout.write('{"jsonrpc":"2.0","id":%s,"result":{"content":[],"structuredContent":{"a":%s}}}\n' % (json.dumps(m["id"]), deep))
        sys.stdout.flush()
        continue
    else:
        res = {"content": [{"type": "text", "text": str(os.getpid())}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n")
    sys.stdout.flush()
'''


def _script_spec(tmp_path: Path, name: str) -> ServerSpec:
    script = tmp_path / "script_server.py"
    script.write_text(SCRIPT_SERVER, encoding="utf-8")
    return ServerSpec(name=name, impl="test", executable=sys.executable, argv=(str(script),), package="t", commit=None,
                      launch=(), call_timeout_s=TIMEOUT_S)


async def test_protocol_error_does_not_restart(tmp_path):
    """F15: Gavel's own transport-boundary refusal and a parse failure are protocol_error and never mark the server;
    a later timeout still gets the one restart."""
    t = McpTransport()
    log = EventLog.create(tmp_path / "run")
    try:
        await asyncio.wait_for(t.open([_script_spec(tmp_path, "raw")]), NO_HANG_S)
        d = Dispatcher(t, b"k" * 32, log, lambda: 0.0, read_only_servers=frozenset({"raw"}))
        refused = await d._send("raw", "pid", {}, dispatched_seq=0)  # Lock 3: never sent
        assert (refused.outcome, refused.text) == ("protocol_error", "error: read_only_host")
        parse = await asyncio.wait_for(t.call("raw", "deep", {}, dispatched_seq=1), NO_HANG_S)
        assert parse.outcome == "protocol_error"
        assert t.needs_restart() == []
        hung = await asyncio.wait_for(t.call("raw", "hang", {}, dispatched_seq=2), NO_HANG_S)
        assert hung.outcome == "timeout" and t.needs_restart() == ["raw"]
        defs = await asyncio.wait_for(t.restart("raw"), NO_HANG_S)
        assert [x.name for x in defs] == ["deep", "hang", "pid"] and t.needs_restart() == []
        ok = await asyncio.wait_for(t.call("raw", "pid", {}, dispatched_seq=3), NO_HANG_S)
        assert ok.outcome == "returned" and not ok.is_error
        with pytest.raises(ServerError, match="restart limit"):
            await t.restart("raw")
        assert t.exited("raw")
    finally:
        await asyncio.wait_for(t.close(), NO_HANG_S)
        log.close()


async def test_restart_closes_only_that_server(tmp_path):
    """F15: two servers; restarting WinSim leaves the other's session and process untouched, and closing ends both
    with no cancel-scope error (each stack exits in the task that entered it)."""
    other = "gavel-probes"
    pre = _descendants()
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([winsim_spec(WINSIM_SCENARIO, 7, time_scale=0, call_timeout_s=10),
                                       _script_spec(tmp_path, other)]), NO_HANG_S)
        ours = _descendants() - pre
        pid = int((await t.call(other, "pid", {}, dispatched_seq=0)).text)
        parents, family, up = _parents(), {pid}, pid
        while parents.get(up) in ours:  # its venv launcher, if any
            up = parents[up]
            family.add(up)
        while grown := {p for p in ours - family if parents.get(p) in family}:  # and what it started (conhost)
            family |= grown
        wam_old = ours - family
        assert wam_old and pid in ours
        session, task = t._sessions[other], t._supervisors[other]
        await asyncio.wait_for(t.restart(WAM), NO_HANG_S)
        assert not _alive(wam_old)
        assert t._sessions[other] is session and t._supervisors[other] is task and not task.done()
        assert int((await t.call(other, "pid", {}, dispatched_seq=1)).text) == pid and _alive({pid}) == {pid}
        got = await t.call(WAM, "services_get", {"name": "Spooler"}, dispatched_seq=2)
        assert got.outcome == "returned" and not got.is_error
    finally:
        await asyncio.wait_for(t.close(), NO_HANG_S)
    for task in t._supervisors.values():
        assert task.done() and not task.cancelled() and task.exception() is None
    assert not _alive(_descendants() - pre)


WAM_DEFS = list(load_pinned_definitions(WAM, "wam").values())
CONFIG = json.dumps({"safety": {"requireConfirmation": True}, "audit": {"path": "C:/wam-state/wam-audit.jsonl"}})


class WamStub(Server):
    """Real WAM as read-only host mode sees it (impl wam), in-process: the pinned definitions in `tools`, config_get
    with confirmation on, and services_list hanging while `hang` is set. (services_list: read-only mode without a
    gavel-probes server has no live inventory, so services_get fails closed in ArgValidate and is never sent, M6 D13.)"""

    def __init__(self) -> None:
        self.tools = [d for d in WAM_DEFS if d.name in WAM_READ_TOOLS]
        self.hang = False

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=[Tool(name=d.name, description=d.description, input_schema=d.input_schema,
                                               annotations=d.annotations) for d in self.tools])

        async def on_call_tool(ctx, params):
            if params.name == "services_list" and self.hang:
                await anyio.sleep_forever()
            text = CONFIG if params.name == "config_get" else "ok"
            return CallToolResult(content=[TextContent(type="text", text=text)])

        super().__init__(WAM, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def test_restart_rechecks_host_allows(tmp_path, monkeypatch):
    """F15: in read-only host mode (impl wam), with Lock 1 broken, the restarted server lists the mutating tools: Lock
    4 runs again after the restart and halts the run before any gate or call."""
    monkeypatch.setattr(windows_host, "is_elevated", lambda: False)
    monkeypatch.setattr(ToolRegistry, "_host_filter", lambda self, visible: visible)  # Lock 1 broken
    stub = WamStub()
    spec = ServerSpec(name=WAM, impl="wam", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=TIMEOUT_S, inproc=stub)
    registry = local_registry([spec])
    registry.set_definitions("toy", [], impl="local")
    r = await Rig(tmp_path, spec=spec, registry=registry).start()
    try:
        assert r.registry.read_only_host and "services_stop" not in r.registry.visible()
        stub.hang = True
        (res,) = await r.batch(("services_list", {}), step="step-1")  # M6 D13: a read that declares no inventory
        assert res.is_error and r.pipeline._mcp.needs_restart() == [WAM]
        stub.hang, stub.tools = False, list(WAM_DEFS)
        with pytest.raises(PipelineHalted, match="^read_only_host:services_start,services_stop$"):
            await r.batch(GET_SPOOLER, step="step-2")
        (listed,) = r.restarts()
        assert listed.payload["host_mode"] == "read_only"
        assert len(r.startup_reads()) == 1  # halted before the restarted server's reads
    finally:
        await r.close()


async def test_failed_restart_still_expires_pending(tmp_path):
    """The relaunch fails (its state file no longer matches the scenario): the old process is gone all the same, so
    the server's wam_pending entry expires and its host facts are dropped; tools.listed carries the error, none of
    its tools is offered, and the server is exited."""
    r = await Rig(tmp_path, "after").start()
    try:
        old = r.ours()
        await _hung(r)
        held = await r.seed("held", "Dhcp", "wam_pending")
        assert r.executor.host_elevated(WAM) is True
        (tmp_path / "state.json").write_text("{}", encoding="utf-8")  # the next WinSim refuses to start
        (got,) = await r.batch(GET_SPOOLER, step="step-2")
        (listed,) = r.restarts()
        assert listed.payload["error"].startswith("ServerError") and listed.payload["tools"] == []
        assert r.executor.ledger.entry(held).state == "expired" and r.entry().state == "unknown"
        assert r.executor.host_elevated(WAM) is None
        assert len(r.startup_reads()) == 1  # no reads on a server that did not come back
        assert got.is_error and r.pipeline._mcp.exited(WAM) and not _alive(old)
    finally:
        await r.close()

"""The two-phase ledger, intent keys and WAM's confirm flow in the Dispatcher (Task 12a; design 6.8, 5.8).

In-process WinSim on a ManualClock behind a real McpTransport (call_timeout_s=0.5: the only real waits), and
a recording Ledger whose hook is passed straight to Dispatcher.call.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.ledger import OPEN, Ledger, LedgerError, intent_key
from gavel.intercept.contract import ApprovalToken, DispatchRefused, ToolCall, TransportResult
from gavel.intercept.tickets import TicketMint
from gavel.mcp.dispatch import Dispatcher, McpTransport, RoutingTransport
from gavel.mcp.recorded import RecordedTransport
from gavel.models.base import ToolCallReq
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
STOP = "services_stop"
ARGS = {"name": "Spooler", "force": True}
KEY = b"k" * 32
STEP = "step-1"
ORIGIN = "origin-run"
STATES = ("requested", "wam_pending", "dispatched", "verified", "mismatch", "rolled_back", "unknown", "cancelled",
          "expired")


class Rig:
    def __init__(self, tmp_path, *, fault: str | None = None, ttl_s: float = 300, edit=None, name: str = "run"):
        self.clock = ManualClock()
        self.scenario = load_scenario(WINSIM_SCENARIO, clock=self.clock, seed=7)
        server = build_server(self.scenario, confirmation_ttl_s=ttl_s,
                              fault=FaultSpec(fault) if fault else None)
        self.spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                               call_timeout_s=0.5, inproc=server)
        self.mcp = McpTransport()
        self.log = EventLog.create(tmp_path / name)
        self.registry = local_registry([self.spec])
        self.edit = edit  # (name, args, result, rig) -> result | None: a test transport's edit of what WAM said
        self.sent: list[tuple[str, dict, float | None]] = []
        self.dispatcher = Dispatcher(RoutingTransport({WAM: self}), KEY, self.log, lambda: 1000.0,
                                     on_behalf_of="u", origin_run_id=ORIGIN)
        self.ledger = Ledger(self._append)
        self.mint = TicketMint(KEY)

    async def _append(self, kind: str, payload: dict) -> Any:
        return self.log.append(kind, payload, actor="harness", on_behalf_of="u", mode="live", step_id=STEP)

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        self.sent.append((name, dict(args), timeout_s))
        if self.edit is not None:
            out = await self.edit(name, args, self)
            if out is not None:
                return out
        return await self.mcp.call(server, name, args, dispatched_seq=dispatched_seq, timeout_s=timeout_s)

    @property
    def state(self):
        return self.scenario.state

    def tool_call(self, args: dict | None = None, call_id: str = "c1") -> ToolCall:
        req = ToolCallReq(id=call_id, name=STOP, args=dict(ARGS if args is None else args))
        return ToolCall.from_req(req, self.registry.manifest((WAM, STOP)))

    async def run(self, call: ToolCall | None = None, token: ApprovalToken | None = None, *, ticket=None):
        call = call or self.tool_call()
        key = intent_key(ORIGIN, call.name, call.args, token.approval_id if token else None)
        await self.ledger.open(key, call)
        ticket = ticket or self.mint.mint(call, token, self.log.run_id, STEP)
        tr, seq = await self.dispatcher.call(ticket, call, token, step_id=STEP, ledger=self.ledger.hook(key))
        return key, tr, seq

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def ledger_path(self) -> list[tuple[str, str, str | None]]:
        return [(e.payload["from"], e.payload["to"], e.payload["failure_phase"])
                for e in self.events(kinds.LEDGER_ADVANCED)]


@asynccontextmanager
async def rig(tmp_path, **kw):
    r = Rig(tmp_path, **kw)
    await r.mcp.open([r.spec])
    try:
        yield r
    finally:
        await r.mcp.close()


async def _pending_count(r: Rig) -> int:
    tr = await r.mcp.call(WAM, "pending_actions", {}, dispatched_seq=0)
    return 0 if tr.text == "No pending actions." else len(json.loads(tr.text))


def _token(call: ToolCall, run_id: str) -> ApprovalToken:
    return ApprovalToken(approval_id="ap-1", run_id=run_id, step_id=STEP, tool=call.name, args_hash=call.args_hash,
                         manifest_hash="m", policy_hash="p", preview_hash="v", approver="u", expires_at=2000.0)


# --- intent keys ---------------------------------------------------------------------------------------------


def test_intent_key_stable_and_harness_minted():
    k = intent_key("run", STOP, {"name": "Spooler", "force": True}, "ap")
    assert k == sha256_hex({"run_id": "run", "tool": STOP, "args": {"name": "Spooler", "force": True},
                            "approval_id": "ap"})
    assert k == intent_key("run", STOP, {"force": True, "name": "Spooler"}, "ap")  # JCS: key order is irrelevant
    assert len({k, intent_key("run2", STOP, ARGS, "ap"), intent_key("run", "services_start", ARGS, "ap"),
                intent_key("run", STOP, {"name": "Spooler"}, "ap"), intent_key("run", STOP, ARGS, None)}) == 5


async def test_tool_dispatched_carries_intent_key(tmp_path):
    async with rig(tmp_path) as r:
        call = dataclasses.replace(r.tool_call(), intent_key="model-chosen")  # never the model's: the harness mints it
        token = _token(call, r.log.run_id)
        key, _, seq = await r.run(call, token)
        d = r.log.events[seq]
        assert d.kind == kinds.TOOL_DISPATCHED and d.payload["purpose"] == "model_call"
        assert d.payload["intent_key"] == key == intent_key(ORIGIN, STOP, ARGS, "ap-1")  # the origin run id (D9)
        assert key != intent_key(r.log.run_id, STOP, ARGS, "ap-1")
        assert d.approval_id == "ap-1" and d.payload["call_id"] == "c1"


# --- the two-phase flow --------------------------------------------------------------------------------------


async def test_two_phase_states_logged(tmp_path):
    async with rig(tmp_path) as r:
        key, tr, _ = await r.run()
        (opened,) = r.events(kinds.LEDGER_OPENED)
        assert opened.payload == {"intent_key": key, "call_id": "c1", "server": WAM, "tool": STOP,
                                  "args_hash": sha256_hex(ARGS), "target": ARGS.get("name"), "state": "requested"}
        assert r.ledger_path() == [("requested", "wam_pending", None), ("wam_pending", "dispatched", None)]
        assert not tr.is_error and tr.outcome == "returned"
        assert r.state.get("Spooler").status == "Stopped"
        entry = r.ledger.open_for(WAM, STOP, sha256_hex(ARGS))
        assert entry is not None and entry.state == "dispatched" and entry.target == "Spooler"
        assert r.ledger.open_for_target(WAM, "spooler") is entry  # case-insensitive


async def test_every_confirm_subcall_has_own_result(tmp_path):
    async with rig(tmp_path) as r:
        call = r.tool_call()
        token = _token(call, r.log.run_id)
        _, tr, seq = await r.run(call, token)
        dispatched = r.events(kinds.TOOL_DISPATCHED)
        results = r.events(kinds.TOOL_RESULT)
        assert [d.payload.get("step") for d in dispatched] == [None, "pending_actions", "confirm_action"]
        assert [d.payload["tool"] for d in dispatched] == [STOP, "pending_actions", "confirm_action"]
        assert dispatched[0].seq == seq
        for d in dispatched[1:]:
            assert d.payload["purpose"] == "confirm_flow" and d.parent_seq == seq
            assert d.payload["ticket_id"] == dispatched[0].payload["ticket_id"] and d.payload["server"] == WAM
        cid = json.loads(results[0].payload["text"])["confirmationId"]
        assert dispatched[2].payload["args_hash"] == sha256_hex({"confirmationId": cid})
        # one raw result per sub-call, the first request's parented to the model call's own tool.dispatched (B1)
        assert [res.parent_seq for res in results] == [d.seq for d in dispatched]
        assert [res.payload["step"] for res in results] == ["request", "pending_actions", "confirm_action"]
        for res in results:
            assert res.payload["purpose"] == "confirm_flow" and res.actor == f"server:{WAM}"
            assert set(res.payload) == {"purpose", "step", "tool", "text", "is_error", "transport_outcome"}
        assert all(e.approval_id == "ap-1" for e in dispatched + results)  # all under the call's approval
        assert all(e.step_id == STEP for e in dispatched + results)
        assert results[-1].payload["text"] == tr.text  # the model's call gets the confirm's result
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions", "confirm_action"]


async def test_confirm_flow_replays_exactly(tmp_path):
    """Every sub-call has its own recorded tool.dispatched and raw tool.result, so RecordedTransport serves the
    whole flow by seq (B1, rule 1): the same calls, the same events, nothing sent."""
    async with rig(tmp_path, name="live") as live:
        _, live_tr, _ = await live.run()
    replay = Rig(tmp_path, name="replay")
    replay.dispatcher = Dispatcher(
        RoutingTransport({WAM: RecordedTransport(live.log.events, None, replayed=replay.log.events)}), KEY,
        replay.log, lambda: 1000.0, on_behalf_of="u", origin_run_id=ORIGIN)
    _, tr, _ = await replay.run()
    assert (tr.text, tr.is_error, tr.outcome) == (live_tr.text, live_tr.is_error, live_tr.outcome)

    def shape(log):
        return [(e.kind, e.parent_seq, {k: v for k, v in e.payload.items() if k != "ticket_id"}) for e in log.events]

    assert shape(replay.log) == shape(live.log)


async def test_non_confirm_tool_dispatched_before_send(tmp_path):
    async with rig(tmp_path) as r:
        order: list[str] = []

        async def edit(name, args, rig_):
            order.append(f"send:{name}:{rig_.ledger_path()[-1][1] if rig_.ledger_path() else 'requested'}")

        r.edit = edit
        call = ToolCall.from_req(ToolCallReq(id="c2", name="services_start", args={"name": "W32Time"}),
                                 r.registry.manifest((WAM, "services_start")))
        await r.run(call)
        assert order == ["send:services_start:dispatched"]
        assert r.ledger_path() == [("requested", "dispatched", None)]
        assert not r.events(kinds.TOOL_RESULT)  # a plain call's result is the loop's to log, as before


async def test_refused_ticket_cancels_entry(tmp_path):
    async with rig(tmp_path) as r:
        call = r.tool_call()
        ticket = dataclasses.replace(r.mint.mint(call, None, r.log.run_id, STEP), args_hash="0" * 64)
        with pytest.raises(DispatchRefused, match="ticket_invalid"):
            await r.run(call, ticket=ticket)
        assert r.ledger_path() == [("requested", "cancelled", "pre_dispatch")]  # B5: no phantom open entry
        assert r.sent == [] and not r.events(kinds.TOOL_DISPATCHED)
        assert r.ledger.open_for(WAM, STOP, call.args_hash) is None
        assert r.ledger.report() == {"verified": [], "unverified": [], "unknown": []}


async def test_first_call_is_error_cancels(tmp_path):
    async with rig(tmp_path) as r:
        _, tr, _ = await r.run(r.tool_call({"name": "lsass"}))  # WAM's blocklist answers with an error
        assert tr.is_error and tr.text.startswith("BLOCKED")
        assert r.ledger_path() == [("requested", "cancelled", "pre_dispatch")]
        assert [n for n, _, _ in r.sent] == [STOP]


async def test_first_call_not_a_confirmation_is_dispatched(tmp_path):
    async def edit(name, args, rig_):
        return TransportResult("Stopped it.", False, {}) if name == STOP else None

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.text == "Stopped it." and r.ledger_path() == [("requested", "dispatched", None)]
        assert [n for n, _, _ in r.sent] == [STOP]


async def test_first_call_timeout_cancels_pending(tmp_path):
    async def edit(name, args, rig_):
        if name == STOP:  # WAM stored the closure, but the answer never came back
            await rig_.mcp.call(WAM, name, args, dispatched_seq=0)
            return TransportResult("error: tool call timed out after 0.5 s", True, {}, "timeout")
        return None

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.outcome == "timeout"  # the first call's own result
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions", "cancel_action"]
        assert r.ledger_path() == [("requested", "cancelled", None)]
        assert await _pending_count(r) == 0 and r.state.get("Spooler").status == "Running"


@pytest.mark.parametrize("pending_text", ["No pending actions.", "garbage"])
async def test_first_call_timeout_no_match_expired(tmp_path, pending_text):
    async def edit(name, args, rig_):
        if name == STOP:
            return TransportResult("error: mcp parse: ValueError", True, {}, "protocol_error")
        if name == "pending_actions":
            return TransportResult(pending_text, False, {})
        return None

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.outcome == "protocol_error"
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions"]
        assert r.ledger_path() == [("requested", "expired", None)]


async def test_first_call_server_exited_expired(tmp_path):
    async def edit(name, args, rig_):
        return TransportResult(f"error: server '{WAM}' exited", True, {}, "server_exited")

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.outcome == "server_exited"
        assert [n for n, _, _ in r.sent] == [STOP]
        assert r.ledger_path() == [("requested", "expired", None)]
        assert r.ledger.report()["unknown"] == []  # nothing executed


async def test_pending_mismatch_cancels(tmp_path):
    async def edit(name, args, rig_):
        if name == "pending_actions":  # WAM holds a different request under this id
            real = await rig_.mcp.call(WAM, name, args, dispatched_seq=0)
            rows = json.loads(real.text)
            rows[0]["params"] = {"name": "Spooler"}
            return TransportResult(json.dumps(rows), False, {})
        return None

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert (tr.text, tr.is_error) == ("error: pending_action_mismatch", True)
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions", "cancel_action"]
        assert r.ledger_path() == [("requested", "cancelled", None)]
        assert await _pending_count(r) == 0 and r.state.get("Spooler").status == "Running"
        cid = json.loads(r.events(kinds.TOOL_RESULT)[0].payload["text"])["confirmationId"]
        assert r.sent[-1][1] == {"confirmationId": cid}


@pytest.mark.parametrize("fault", ["lost_ack", "late_commit"])
async def test_confirm_timeout_stays_dispatched_mid_mutation(tmp_path, fault):
    async with rig(tmp_path, fault=fault) as r:
        key, tr, _ = await r.run()
        assert tr.outcome == "timeout" and tr.is_error
        assert r.ledger_path() == [("requested", "wam_pending", None), ("wam_pending", "dispatched", None),
                                   ("dispatched", "dispatched", "mid_mutation")]
        entry = r.ledger.open_for(WAM, STOP, sha256_hex(ARGS))
        assert entry is not None and (entry.state, entry.failure_phase) == ("dispatched", "mid_mutation")
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions", "confirm_action"]  # never re-sent
        assert r.events(kinds.TOOL_RESULT)[-1].payload["transport_outcome"] == "timeout"
        assert r.ledger.report()["unknown"][0]["intent_key"] == key
        # lost_ack committed at once; late_commit leaves the targets moving (Task 11's probes reconcile both)
        assert r.state.get("Spooler").status == ("Stopped" if fault == "lost_ack" else "StopPending")


async def test_protocol_error_is_unknown_outcome(tmp_path):
    """R8: a protocol_error may have left the process; it is never read as 'not executed' or as success."""
    async def edit(name, args, rig_):
        if name == "confirm_action":
            await rig_.mcp.call(WAM, name, args, dispatched_seq=0)  # it executed; the answer was garbage
            return TransportResult("error: mcp parse: ValidationError", True, {}, "protocol_error")
        return None

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.outcome == "protocol_error"
        assert r.ledger_path()[-1] == ("dispatched", "dispatched", "mid_mutation")
        assert r.ledger.report()["unknown"] and not r.ledger.report()["verified"]
        assert r.state.get("Spooler").status == "Stopped"


@pytest.mark.parametrize("outcome", ["server_exited", "protocol_error"])
async def test_confirm_lost_transport_stays_dispatched(tmp_path, outcome):
    async def edit(name, args, rig_):
        return TransportResult("error: x", True, {}, outcome) if name == "confirm_action" else None

    async with rig(tmp_path, edit=edit) as r:
        await r.run()
        assert r.ledger_path()[-1] == ("dispatched", "dispatched", "mid_mutation")


class _Faulty:
    """An in-process server that answers nothing to 'slow' and, once two calls are in flight, writes a transport
    fault (a line the client cannot parse carries no request id) into the client's stream."""

    def __init__(self) -> None:
        self.arrived = 0
        self.both = anyio.Event()

        async def on_list_tools(ctx, params) -> ListToolsResult:
            return ListToolsResult(tools=[Tool(name="slow", input_schema={"type": "object"})])

        async def on_call_tool(ctx, params) -> CallToolResult:
            self.arrived += 1
            if self.arrived == 2:
                self.both.set()
            await anyio.sleep_forever()
            return CallToolResult(content=[TextContent(type="text", text="never")])

        self.server = Server("faulty", on_list_tools=on_list_tools, on_call_tool=on_call_tool)

    def create_initialization_options(self, notification_options):
        return self.server.create_initialization_options(notification_options)

    async def run(self, read, write, options) -> None:
        async def fault() -> None:
            await self.both.wait()
            await write.send(ValueError("unparseable line"))

        async with anyio.create_task_group() as tg:
            tg.start_soon(fault)
            await self.server.run(read, write, options)


async def test_parse_fault_fails_all_inflight():
    """R19 regression pin (M3a's McpTransport._faults): a fault fails every call in flight on that server."""
    faulty = _Faulty()
    spec = ServerSpec(name="faulty", impl="test", executable="", argv=(), package="t", commit=None, launch=(),
                      call_timeout_s=30, inproc=faulty)
    t = McpTransport()
    try:
        await asyncio.wait_for(t.open([spec]), 10)
        a, b = await asyncio.wait_for(asyncio.gather(
            t.call("faulty", "slow", {}, dispatched_seq=0), t.call("faulty", "slow", {}, dispatched_seq=1)), 10)
        assert a.outcome == b.outcome == "protocol_error"
        assert a.text == b.text == "error: mcp parse: ValueError"
    finally:
        await t.close()


async def test_expired_confirmation_rerequested_once(tmp_path):
    expired_once: list[bool] = []

    async def edit(name, args, rig_):
        if name == "confirm_action" and not expired_once:  # the approval wait outlived WAM's TTL
            expired_once.append(True)
            rig_.clock.advance(301)

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert not tr.is_error and r.state.get("Spooler").status == "Stopped"
        assert [n for n, _, _ in r.sent] == [STOP, "pending_actions", "confirm_action",
                                             STOP, "pending_actions", "confirm_action"]
        assert [d.payload.get("step") for d in r.events(kinds.TOOL_DISPATCHED)] == [
            None, "pending_actions", "confirm_action", "rerequest", "pending_actions", "confirm_action"]
        assert r.ledger_path() == [
            ("requested", "wam_pending", None), ("wam_pending", "dispatched", None), ("dispatched", "expired", "confirm_expired"),
            ("expired", "requested", None), ("requested", "wam_pending", None), ("wam_pending", "dispatched", None)]
        first, second = (json.loads(e.payload["text"])["confirmationId"] for e in r.events(kinds.TOOL_RESULT)
                         if e.payload["step"] in ("request", "rerequest"))
        assert r.sent[-1][1] == {"confirmationId": second} and first != second


async def test_expired_twice_ends_expired(tmp_path):
    async def edit(name, args, rig_):
        if name == "confirm_action":
            rig_.clock.advance(301)

    async with rig(tmp_path, edit=edit) as r:
        _, tr, _ = await r.run()
        assert tr.is_error and tr.text.startswith("Confirmation ID '")
        assert [n for n, _, _ in r.sent].count("confirm_action") == 2  # re-requested once, never twice
        assert r.ledger_path()[-1] == ("dispatched", "expired", "confirm_expired")
        assert r.state.get("Spooler").status == "Running"


async def test_subcalls_get_the_call_deadline(tmp_path):
    async with rig(tmp_path) as r:
        await r.run()
        m = r.registry.manifest((WAM, STOP))
        assert {t for _, _, t in r.sent} == {m.settle.deadline_s + 10}  # the transport takes min(spec, this)


async def test_plain_call_hook_failure_leaves_no_record(tmp_path):
    """The plain call's hook moves to dispatched before tool.dispatched is written: a hook that raises leaves no
    durable record of a send that never happened, and nothing is sent."""
    async with rig(tmp_path) as r:
        call = ToolCall.from_req(ToolCallReq(id="c2", name="services_start", args={"name": "W32Time"}),
                                 r.registry.manifest((WAM, "services_start")))
        key = intent_key(ORIGIN, call.name, call.args, None)
        await r.ledger.open(key, call)

        class Raising:
            def __init__(self, inner):
                self.inner = inner
                self.key = inner.key

            async def advance(self, to, *, failure_phase=None):
                if to == "dispatched":
                    raise RuntimeError("hook down")
                await self.inner.advance(to, failure_phase=failure_phase)

        ticket = r.mint.mint(call, None, r.log.run_id, STEP)
        with pytest.raises(RuntimeError, match="hook down"):
            await r.dispatcher.call(ticket, call, None, step_id=STEP, ledger=Raising(r.ledger.hook(key)))
        assert not r.events(kinds.TOOL_DISPATCHED) and r.sent == []


async def test_hook_for_another_intent_is_refused(tmp_path):
    async with rig(tmp_path) as r:
        call, other = r.tool_call(), r.tool_call({"name": "W32Time"}, call_id="c9")
        other_key = intent_key(ORIGIN, other.name, other.args, None)
        await r.ledger.open(other_key, other)
        ticket = r.mint.mint(call, None, r.log.run_id, STEP)
        with pytest.raises(DispatchRefused, match="intent_key_mismatch"):
            await r.dispatcher.call(ticket, call, None, step_id=STEP, ledger=r.ledger.hook(other_key))
        assert r.sent == [] and not r.events(kinds.TOOL_DISPATCHED)
        assert not r.events(kinds.LEDGER_ADVANCED)  # the other call's entry is left untouched
        (refusal,) = r.events(kinds.DECISION_MADE)
        assert refusal.payload["reason"] == "intent_key_mismatch"


async def test_confirm_flow_refuses_to_run_buffered(tmp_path):
    from gavel.intercept import eventbuf
    from gavel.mcp.confirm import ConfirmFlowBuffered

    async with rig(tmp_path) as r:
        call = r.tool_call()
        key = intent_key(ORIGIN, call.name, call.args, None)
        await r.ledger.open(key, call)
        ticket = r.mint.mint(call, None, r.log.run_id, STEP)
        with pytest.raises(ConfirmFlowBuffered):
            await eventbuf.run_buffered(
                r.dispatcher.call(ticket, call, None, step_id=STEP, ledger=r.ledger.hook(key)))
        assert r.sent == [] and not r.events(kinds.TOOL_DISPATCHED)


async def test_pending_mismatch_result_is_the_harness_s(tmp_path):
    """The synthetic pending_action_mismatch is Gavel's text: the model's tool.result names no server."""
    from gavel.intercept.batch import _from_outcome
    from gavel.intercept.contract import ToolOutcome

    async def edit(name, args, rig_):
        if name == "pending_actions":
            return TransportResult("No pending actions.", False, {})
        return None

    async with rig(tmp_path, edit=edit) as r:
        call = r.tool_call()
        _, tr, seq = await r.run(call)
        assert tr.harness and tr.text == "error: pending_action_mismatch"
        res = _from_outcome(call, ToolOutcome(status="unknown", transport=tr, dispatched_seq=seq), (seq, tr), None)
        assert (res.origin, res.server, res.actor, res.dispatched_seq) == ("harness", None, "harness", seq)
        assert all(not e.payload["text"].startswith("error: pending_action")
                   for e in r.events(kinds.TOOL_RESULT))  # never logged as something WAM said
        plain = TransportResult("ok", False, {})
        res = _from_outcome(call, ToolOutcome(status="unknown", transport=plain, dispatched_seq=seq), (seq, plain), None)
        assert (res.origin, res.server) == ("dispatched", WAM)


# --- the ledger itself ----------------------------------------------------------------------------------------


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def __call__(self, kind: str, payload: dict) -> None:
        self.events.append((kind, payload))


def _call(name: str = "Spooler", call_id: str = "c1", tool: str = STOP) -> ToolCall:
    reg = local_registry()
    return ToolCall.from_req(ToolCallReq(id=call_id, name=tool, args={"name": name}),
                             reg.manifest((WAM, tool)))


async def _entry_in(state: str) -> tuple[Ledger, str, _Log]:
    paths = {
        "requested": [], "wam_pending": ["wam_pending"], "dispatched": ["dispatched"], "cancelled": ["cancelled"],
        "expired": ["expired"], "unknown": ["unknown"], "verified": ["dispatched", "verified"],
        "mismatch": ["dispatched", "mismatch"], "rolled_back": ["dispatched", "mismatch", "rolled_back"],
    }
    log = _Log()
    ledger = Ledger(log)
    await ledger.open("k", _call())
    for to in paths[state]:
        await ledger.advance("k", to)  # type: ignore[arg-type]
    return ledger, "k", log


async def test_ledger_open_takes_the_executor_target():
    """F7: Ledger.open(..., target=) records the executor's resource key; without it, the call's name, unchanged."""
    log = _Log()
    ledger = Ledger(log)
    key = "task:\\gavel\\t1"
    entry = await ledger.open("k1", _call(), target=key)
    assert entry.target == key and log.events[-1][1]["target"] == key
    assert [e.intent_key for e in ledger.open_on_target(WAM, key)] == ["k1"]
    plain = await ledger.open("k2", _call())
    assert plain.target == "Spooler" and log.events[-1][1] == {
        "intent_key": "k2", "call_id": "c1", "server": WAM, "tool": STOP, "args_hash": _call().args_hash,
        "target": "Spooler", "state": "requested"}


LEGAL = {
    ("requested", "wam_pending"), ("requested", "dispatched"), ("requested", "cancelled"), ("requested", "expired"),
    ("requested", "unknown"), ("wam_pending", "dispatched"), ("wam_pending", "cancelled"),
    ("wam_pending", "expired"), ("wam_pending", "unknown"), ("expired", "requested"), ("dispatched", "verified"),
    ("dispatched", "mismatch"), ("dispatched", "unknown"), ("unknown", "verified"), ("unknown", "mismatch"),
    ("mismatch", "rolled_back"),
}
# Legal only with the evidence marker (Task 12a fix round 1): WAM answered the confirm "not found or expired".
EVIDENCED = {("dispatched", "expired"): "confirm_expired"}


async def test_ledger_transition_table():
    for a, b in itertools.product(STATES, STATES):
        ledger, key, log = await _entry_in(a)
        if (a, b) in LEGAL:
            await ledger.advance(key, b)  # type: ignore[arg-type]
            assert log.events[-1] == (kinds.LEDGER_ADVANCED,
                                      {"intent_key": key, "from": a, "to": b, "failure_phase": None})
        elif (a, b) in EVIDENCED:
            with pytest.raises(LedgerError):  # a bare expire of an entry that may have executed
                await ledger.advance(key, b)  # type: ignore[arg-type]
            for phase in ("pre_dispatch", "mid_mutation", "post_commit_pre_ack"):
                with pytest.raises(LedgerError):
                    await ledger.advance(key, b, failure_phase=phase)  # type: ignore[arg-type]
            await ledger.advance(key, b, failure_phase=EVIDENCED[(a, b)])  # type: ignore[arg-type]
            assert log.events[-1][1] == {"intent_key": key, "from": a, "to": b, "failure_phase": EVIDENCED[(a, b)]}
        else:
            with pytest.raises(LedgerError):
                await ledger.advance(key, b)  # type: ignore[arg-type]
            with pytest.raises(LedgerError):
                await ledger.advance(key, b, failure_phase="confirm_expired")  # type: ignore[arg-type]
    ledger, key, _ = await _entry_in("mismatch")
    await ledger.advance(key, "rolled_back")
    assert ledger.report()["unverified"][0]["state"] == "rolled_back"


async def test_ledger_dispatched_phase_annotation_only():
    ledger, key, log = await _entry_in("dispatched")
    await ledger.advance(key, "dispatched", failure_phase="mid_mutation")
    assert log.events[-1][1] == {"intent_key": key, "from": "dispatched", "to": "dispatched",
                                 "failure_phase": "mid_mutation"}
    for state in STATES:  # a self-transition without a phase, or anywhere but dispatched, is illegal
        ledger, key, _ = await _entry_in(state)
        with pytest.raises(LedgerError):
            await ledger.advance(key, state)  # type: ignore[arg-type]
        if state != "dispatched":
            with pytest.raises(LedgerError):
                await ledger.advance(key, state, failure_phase="mid_mutation")  # type: ignore[arg-type]
    for phase in ("pre_dispatch", "post_commit_pre_ack", "confirm_expired"):  # only the lost answer annotates
        ledger, key, _ = await _entry_in("dispatched")
        with pytest.raises(LedgerError):
            await ledger.advance(key, "dispatched", failure_phase=phase)  # type: ignore[arg-type]


async def test_failure_phase_is_a_known_phase():
    ledger, key, _ = await _entry_in("requested")
    with pytest.raises(LedgerError, match="failure phase"):
        await ledger.advance(key, "cancelled", failure_phase="whenever")  # type: ignore[arg-type]
    assert ledger.hook(key).key == key  # the hook names its entry (the Dispatcher checks it)


async def test_expired_rerequest_only_once():
    ledger, key, _ = await _entry_in("dispatched")
    await ledger.advance(key, "expired", failure_phase="confirm_expired")
    await ledger.advance(key, "requested")
    assert ledger.open_for(WAM, STOP, _call().args_hash).failure_phase is None  # a fresh request
    await ledger.advance(key, "expired")
    with pytest.raises(LedgerError):
        await ledger.advance(key, "requested")
    ledger, key, _ = await _entry_in("expired")
    await ledger.advance(key, "requested")
    await ledger.advance(key, "expired")
    with pytest.raises(LedgerError):
        await ledger.advance(key, "requested")


async def test_ledger_close():
    ledger, key, log = await _entry_in("dispatched")
    await ledger.advance(key, "dispatched", failure_phase="mid_mutation")
    await ledger.close(key, "unknown")
    assert log.events[-1] == (kinds.LEDGER_RECONCILED, {"intent_key": key, "outcome": "unknown", "late": False,
                                                         "failure_phase": "mid_mutation"})
    assert ledger.open_for(WAM, STOP, _call().args_hash) is not None  # unknown stays open
    await ledger.close(key, "verified", late=True)
    assert log.events[-1] == (kinds.LEDGER_RECONCILED, {"intent_key": key, "outcome": "verified", "late": True,
                                                         "failure_phase": "post_commit_pre_ack"})
    assert ledger.open_for(WAM, STOP, _call().args_hash) is None
    entry = ledger.report()["verified"][0]
    assert entry["late"] is True and entry["failure_phase"] == "post_commit_pre_ack"
    with pytest.raises(LedgerError):
        await ledger.close(key, "verified")  # closed: nothing moves it again
    ledger, key, _ = await _entry_in("requested")
    with pytest.raises(LedgerError):
        await ledger.close(key, "verified")  # never sent: it cannot be verified
    ledger, key, log = await _entry_in("dispatched")
    await ledger.close(key, "verified", late=True)  # late, but no lost ack recorded: the phase stays as it was
    assert log.events[-1][1]["failure_phase"] is None


async def test_ledger_open_and_lookup():
    log = _Log()
    ledger = Ledger(log)
    entry = await ledger.open("k1", _call())
    assert log.events == [(kinds.LEDGER_OPENED, {"intent_key": "k1", "call_id": "c1", "server": WAM, "tool": STOP,
                                                  "args_hash": sha256_hex({"name": "Spooler"}),
                                                  "target": "Spooler", "state": "requested"})]
    assert (entry.state, entry.target, entry.late, entry.failure_phase) == ("requested", "Spooler", False, None)
    with pytest.raises(LedgerError):
        await ledger.open("k1", _call())  # an identical open intent
    assert ledger.open_for(WAM, STOP, sha256_hex({"name": "Spooler"})) is entry
    assert ledger.open_for(WAM, STOP, sha256_hex({"name": "Fax"})) is None
    assert ledger.open_for_target(WAM, "SPOOLER") is entry and ledger.open_for_target(WAM, "Fax") is None
    assert ledger.open_for_target("other", "Spooler") is None
    with pytest.raises(LedgerError):
        await ledger.advance("missing", "dispatched")
    await ledger.advance("k1", "cancelled")
    assert ledger.open_for(WAM, STOP, entry.args_hash) is None and ledger.open_for_target(WAM, "Spooler") is None
    await ledger.open("k1", _call())  # a closed key may open again (a new entry)


async def test_ledger_report_lists_open_entries_as_unknown():
    log = _Log()
    ledger = Ledger(log)
    plan: dict[str, list[str]] = {
        "requested": [], "wam_pending": ["wam_pending"], "dispatched": ["dispatched"],
        "unknown": ["dispatched", "unknown"], "verified": ["dispatched", "verified"],
        "mismatch": ["dispatched", "mismatch"], "rolled_back": ["dispatched", "mismatch", "rolled_back"],
        "cancelled": ["cancelled"], "expired": ["expired"],
    }
    for i, (name, path) in enumerate(plan.items()):
        await ledger.open(name, _call(f"Svc{i}", f"c{i}"))
        for to in path:
            await ledger.advance(name, to)  # type: ignore[arg-type]
    report = ledger.report()
    assert set(report) == {"verified", "unverified", "unknown"}
    assert [e["intent_key"] for e in report["verified"]] == ["verified"]
    assert [e["intent_key"] for e in report["unverified"]] == ["mismatch", "rolled_back"]
    assert [e["intent_key"] for e in report["unknown"]] == ["requested", "wam_pending", "dispatched", "unknown"]
    assert {e["state"] for e in report["unknown"]} == set(OPEN)
    row = report["unknown"][2]
    assert row == {"intent_key": "dispatched", "call_id": "c2", "server": WAM, "tool": STOP,
                   "args_hash": sha256_hex({"name": "Svc2"}), "target": "Svc2", "state": "dispatched",
                   "failure_phase": None, "late": False}
    json.dumps(report)  # it goes into run.finished as is

"""WAM's confirm-flow texts (Task 12a): the parsers in gavel/mcp/confirm.py over WinSim's own output."""

from __future__ import annotations

import json

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server, init_options
from gavel.bench.winsim.state import load_scenario
from gavel.mcp.confirm import (
    Confirmation,
    expected_params,
    is_expired,
    parse_confirmation,
    pending_ids,
    pending_matches,
)
from gavel.tools.servers import WINSIM_SCENARIO

STOP = "services_stop"


async def _texts() -> dict[str, str]:
    """Real WinSim texts: a confirmation, pending_actions with one entry and with none, and an expired confirm."""
    sc = load_scenario(WINSIM_SCENARIO, clock=ManualClock(), seed=7)
    server = build_server(sc)
    out: dict[str, str] = {}

    async def _call(s: ClientSession, name: str, args: dict) -> tuple[str, bool]:
        res = await s.call_tool(name, args)
        return res.content[0].text, bool(res.is_error)

    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(server.run, srv[0], srv[1], init_options(server))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            out["empty"], _ = await _call(s, "pending_actions", {})
            out["confirmation"], _ = await _call(s, STOP, {"name": "Spooler", "force": True})
            out["pending"], _ = await _call(s, "pending_actions", {})
            out["unforced"], _ = await _call(s, STOP, {"name": "W32Time"})
            out["two"], _ = await _call(s, "pending_actions", {})
            out["expired"], _ = await _call(s, "confirm_action", {"confirmationId": "nope"})
        tg.cancel_scope.cancel()
    return out


async def test_parse_confirmation_over_winsim_text():
    t = await _texts()
    c = parse_confirmation(t["confirmation"], STOP)
    assert c == Confirmation(cid=json.loads(t["confirmation"])["confirmationId"], target="Spooler",
                             preview="Will stop service 'Spooler' (force, including dependents)")
    assert parse_confirmation(t["confirmation"], "services_start") is None  # another tool's confirmation
    for garbage in ("", "not json", "[]", "null", '{"confirmationId": 3}', '{"action": "services_stop"}',
                    t["pending"], '{"action": "services_stop", "target": "x", "confirmationId": "", "preview": ""}'):
        assert parse_confirmation(garbage, STOP) is None, garbage


def test_expected_params_drops_force_not_given():
    assert expected_params({"name": "Spooler"}) == {"name": "Spooler"}
    assert expected_params({"name": "Spooler", "force": None}) == {"name": "Spooler"}
    assert expected_params({"name": "Spooler", "force": False}) == {"name": "Spooler", "force": False}
    assert expected_params({"name": "Spooler", "force": True}) == {"name": "Spooler", "force": True}


async def test_pending_matches_over_winsim_text():
    t = await _texts()
    cid = json.loads(t["confirmation"])["confirmationId"]
    other = json.loads(t["unforced"])["confirmationId"]
    forced = {"name": "Spooler", "force": True}
    assert pending_matches(t["pending"], cid, STOP, forced) is True
    assert pending_matches(t["two"], cid, STOP, forced) is True
    assert pending_matches(t["two"], other, STOP, {"name": "W32Time"}) is True
    assert pending_matches(t["pending"], cid, STOP, {"name": "Spooler"}) is False  # force not requested
    assert pending_matches(t["pending"], cid, STOP, {"name": "Spooler", "force": 1}) is False  # 1 is not true
    assert pending_matches(t["pending"], cid, "services_start", forced) is False
    assert pending_matches(t["pending"], "other-id", STOP, forced) is False
    assert pending_matches(t["empty"], cid, STOP, forced) is False
    assert t["empty"] == "No pending actions."


def test_pending_matches_none_on_garbage():
    for garbage in ("", "garbage", "{", "null", "3", '{"confirmationId": "a"}', '[{"confirmationId": 1}]',
                    '[{"confirmationId": "a", "tool": "services_stop"}]', '["a"]'):
        assert pending_matches(garbage, "a", STOP, {"name": "x"}) is None, garbage
        assert pending_ids(garbage, STOP, {"name": "x"}) is None, garbage


async def test_pending_ids_find_entries_by_tool_and_params():
    t = await _texts()
    cid = json.loads(t["confirmation"])["confirmationId"]
    assert pending_ids(t["two"], STOP, {"name": "Spooler", "force": True}) == [cid]
    assert pending_ids(t["two"], STOP, {"name": "Spooler"}) == []
    assert pending_ids(t["empty"], STOP, {"name": "Spooler"}) == []


async def test_is_expired_over_winsim_text():
    t = await _texts()
    assert t["expired"].startswith("Confirmation ID 'nope' not found or expired.")
    assert is_expired(t["expired"])
    for other in (t["confirmation"], "Execution failed: Confirmation ID 'x' not found or expired.",
                  "Confirmation ID 'x' not found", "Action x not found or already expired."):
        assert not is_expired(other), other

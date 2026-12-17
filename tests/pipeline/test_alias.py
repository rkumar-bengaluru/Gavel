"""Aliases in the loop (M6 D14): the model's alias becomes the canonical name before any gate runs, tool.proposed keeps
both, and an unknown name is never guessed at. A generic in-process WinSim; the alias is set on the rig's registry."""

from __future__ import annotations

from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from fakes.inventory import InventoryRig
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.manifest import Overlay
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.servers import ServerSpec

REJECT = ApprovalDecision("reject", "human:x")
WAM = "windows-admin-mcp"


def aliased(r: InventoryRig, **aliases: str) -> InventoryRig:
    """canonical=alias for the visible tools, for the profile `p`."""
    for tool, alias in aliases.items():
        m = r.registry.manifests[(WAM, tool)]
        r.registry.manifests[(WAM, tool)] = m.model_copy(update={"description_overlays": {
            "p": Overlay(description=f"Do {tool}.\nPrivilege: {m.risk}.", alias=alias)}})
    r.registry.overlay_profile = "p"
    return r


def call(name: str, args: dict, id: str = "c1") -> ToolCallReq:
    return ToolCallReq(id=id, name=name, args=args)


async def test_alias_maps_before_gates(tmp_path):
    r = aliased(InventoryRig(tmp_path, decisions=[REJECT],
                             script=[make_response(tool_calls=[call("stop_service", {"name": "Spooler"})]),
                                     make_response("done")]), services_stop="stop_service")
    assert (await r.live("stop it")).status == "completed"
    [proposed] = r.events(kinds.TOOL_PROPOSED)
    assert (proposed.payload["name"], proposed.payload["name_as_called"]) == ("services_stop", "stop_service")
    decided = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload.get("call_id") == "c1"]
    assert {d["tool"] for d in decided} == {"services_stop"}
    pin = [d for d in decided if d["interceptor"].startswith("tool_pin")]
    assert pin and all(d["verdict"] == "Abstain" for d in pin)  # the pin of the canonical key was found
    [card] = r.port.cards  # the destructive tool reached the human under its canonical name
    assert card.tool == "services_stop"
    offered = [t.name for t in r.adapter.requests[0].tools]
    assert "stop_service" in offered and "services_stop" not in offered
    [assistant] = [m for m in r.adapter.requests[1].messages if m.role == "assistant"]
    assert [c.name for c in assistant.tool_calls] == ["stop_service"]  # history shows the name the model used


async def test_alias_call_is_repaired_like_the_canonical_one(tmp_path):
    """ArgValidate and its live-inventory repair see the canonical tool."""
    r = aliased(InventoryRig(tmp_path, script=[make_response(tool_calls=[call("get_service", {"name": "SpoolerX"})]),
                                               make_response("done")]), services_get="get_service")
    await r.live("read it")
    [t] = [e.payload for e in r.events(kinds.ARGS_TRANSFORMED)]
    assert t["after"] == {"name": "Spooler"}
    assert [e.payload["tool"] for e in r.dispatched("model_call")] == ["services_get"]


async def test_unknown_name_never_fuzzy_matched(tmp_path):
    r = aliased(InventoryRig(tmp_path, script=[make_response(tool_calls=[call("services_stp", {"name": "Spooler"})]),
                                               make_response("done")]), services_stop="stop_service")
    await r.live("stop it")
    [proposed] = r.events(kinds.TOOL_PROPOSED)
    assert proposed.payload["name"] == "services_stp" and "name_as_called" not in proposed.payload
    decided = [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload.get("call_id") == "c1"]
    # the floor refuses a name with no manifest before ManifestGate would (same reason); nothing else judges it
    assert [(d["effective"], d["reason"]) for d in decided] == [("Deny", "tool_not_available")]
    assert r.events(kinds.ARGS_TRANSFORMED) == [] and r.dispatched("model_call") == [] and r.port.cards == []
    [res] = [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload["purpose"] == "model_call"]
    assert res["is_error"] and "stop_service" in res["text"] and "services_stop" not in res["text"]


async def test_a_canonical_name_still_works_and_an_alias_is_not_resolved(tmp_path):
    """resolve() never accepts an alias: only the loop maps it. Called directly, an alias is an unknown name."""
    r = aliased(InventoryRig(tmp_path), services_get="get_service")
    await r.start()
    [direct] = await r.batch(("get_service", {"name": "Spooler"}))
    assert direct.is_error and "not available" in direct.text
    [canonical] = await r.batch(("services_get", {"name": "Spooler"}), step="step-2")
    assert not canonical.is_error


class Defines(Server):
    """An in-process server whose listing holds services_list and `machine_summary`, which no manifest names."""

    def __init__(self) -> None:
        tools = [Tool(name=d.name, description=d.description, input_schema=d.input_schema)
                 for d in load_pinned_definitions(WAM, "winsim").values() if d.name == "services_list"]
        tools.append(Tool(name="machine_summary", description="x", input_schema={"type": "object"}))
        self.calls: list[str] = []

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=tools)

        async def on_call_tool(ctx, params):
            self.calls.append(params.name)
            return CallToolResult(content=[TextContent(type="text", text="{}")])

        super().__init__(WAM, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def test_alias_equal_to_a_listed_definition_refuses_the_run_cleanly(tmp_path):
    """F28 end to end: the definitions arrive when the Pipeline opens the server; an alias equal to a name they hold is
    a ManifestError there, which ends the run as errored (no traceback), with nothing dispatched."""
    server = Defines()
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=5, inproc=server)
    registry = local_registry([spec])
    registry.set_definitions("toy", [], impl="local")
    key = (WAM, "services_list")
    registry.manifests[key] = registry.manifests[key].model_copy(update={"description_overlays": {
        "p": Overlay(description="List.\nPrivilege: read.", alias="machine_summary")}})
    registry.overlay_profile = "p"
    log = EventLog.create(tmp_path / "run")
    budgets, state = Budgets(tokens=10**6), BudgetState()
    ex = InProcessChangeExecutor(registry, servers=[spec])
    profile = load_profile("test-frontier")
    adapter = FakeAdapter(profile, [make_response("hello")])
    p = Pipeline(required_interceptors(registry, budgets, state, ex), log,
                 Principal(user="u", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
                 registry=registry, servers=[spec], adapter=adapter, executor=ex)
    try:
        result = await run("t", profile=profile, port=p, log=log, principal="u", budgets=budgets, budget_state=state)
    finally:
        log.close()
    assert result.status == "errored" and adapter.requests == [] and server.calls == []
    [finished] = [e.payload for e in log.events if e.kind == kinds.RUN_FINISHED]
    assert "ManifestError" in finished["error"] and "machine_summary" in finished["error"]
    assert not [e for e in log.events if e.kind == kinds.TOOL_DISPATCHED]

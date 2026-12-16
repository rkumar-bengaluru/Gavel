"""ArgValidate v2 (M6 Task 13, D12): findings, the wrong-tool check, missing arguments, terminal-alone,
write-after-failed-read, the floor's missing-argument text and the fault card."""

from conftest import registry_of

from gavel.approval.cards import build_card
from gavel.change.inventory import InventoryRow
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.argval.finding import ArgFinding
from gavel.intercept.argval.siblings import failed_read_target, wrong_tool
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.contract import Deny, Escalate, Hook, InterceptContext, Principal, ToolCall
from gavel.intercept.floor import floor_refusal
from gavel.intercept.history import HistoryView
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ToolManifest, load_manifests

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
SCHEMAS = {
    "svc_get": ("read", {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}),
    "svc_list": ("read", {"type": "object", "properties": {"filter": {"type": "string"}}}),
    "svc_stop": ("destructive", {"type": "object", "properties": {"name": {"type": "string"}, "force": {"type": "boolean"}},
                                 "required": ["name"]}),
    "svc_find": ("read", {"type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"]}),
}


def _manifest(tool, risk, category="svc", server="toy"):
    return ToolManifest(tool=tool, server=server, risk=risk, model_visible=True, category=category)


def _registry():
    ms = [_manifest(n, r) for n, (r, _) in SCHEMAS.items()]
    return registry_of(ms, [ToolSpec(name=n, description="d", input_schema=s) for n, (_, s) in SCHEMAS.items()])


def _ctx(reg, tool, args, *, history=None, step_id="s1", call_id="c1"):
    key = reg.visible()[tool]
    call = ToolCall(id=call_id, server=key[0], name=tool, args=args, args_hash=sha256_hex(args),
                    manifest=reg.manifests[key])
    return InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id=step_id, seq=0, mode="live",
                            principal=PRINCIPAL, actor="harness", on_behalf_of="u", tool=call, history=history)


# --- findings, wrong tool ---------------------------------------------------------------------------------------


def test_finding_payload_shape():
    assert ArgFinding("name", "bad", ("a",)).as_payload() == {"field": "name", "reason": "bad", "candidates": ["a"]}
    assert ArgFinding(None, "bad").as_payload() == {"field": None, "reason": "bad", "candidates": []}


async def test_invalid_args_carries_finding_with_field():
    reg = _registry()
    v = await ArgValidate(reg).evaluate(_ctx(reg, "svc_get", {"name": 5}))
    assert isinstance(v, Deny) and v.reason == "invalid_args"
    assert v.finding["field"] == "name" and v.finding["candidates"] == [] and v.finding["reason"]


def test_wrong_tool_undeclared_key_suggests_equal_risk_sibling():
    # svc_get called with `pattern`, which only its read sibling svc_find declares and which svc_find accepts
    assert wrong_tool({"name": "x", "pattern": "p"}, "svc_get", "read", SCHEMAS) is None  # no one sibling fits both
    assert wrong_tool({"pattern": "p"}, "svc_get", "read", SCHEMAS) == "svc_find"


async def test_wrong_tool_deny_names_the_sibling():
    reg = _registry()
    v = await ArgValidate(reg).evaluate(_ctx(reg, "svc_get", {"pattern": "p"}))
    assert isinstance(v, Deny) and v.reason == "wrong_tool"
    assert "did you mean svc_find?" in v.model_message
    assert v.finding["candidates"] == ["svc_find"] and v.finding["field"] == "pattern"


def test_read_never_gets_write_suggestion():
    # svc_stop declares both keys but is higher risk than a read: never suggested
    assert wrong_tool({"name": "Spooler", "force": True}, "svc_get", "read", SCHEMAS) is None
    # a write may be steered to a read sibling (equal or lower risk)
    assert wrong_tool({"filter": "a"}, "svc_stop", "destructive", SCHEMAS) == "svc_list"


def test_wrong_tool_needs_exactly_one_sibling_and_some_args():
    two = {**SCHEMAS, "svc_find2": ("read", SCHEMAS["svc_find"][1])}
    assert wrong_tool({"pattern": "p"}, "svc_get", "read", two) is None
    assert wrong_tool({}, "svc_stop", "destructive", SCHEMAS) is None
    assert wrong_tool({"pattern": "p"}, "unknown", "read", SCHEMAS) is None


async def test_read_with_write_only_key_is_not_denied_by_arg_validate():
    reg = _registry()
    assert await ArgValidate(reg).evaluate(_ctx(reg, "svc_get", {"name": "Spooler", "force": True})) is None


async def test_missing_unguarded_required_names_field():
    reg = _registry()
    v = await ArgValidate(reg).evaluate(_ctx(reg, "svc_stop", {"force": True}))
    assert isinstance(v, Deny) and not isinstance(v, Escalate) and v.reason == "invalid_args"
    assert v.finding["field"] == "name"
    assert "missing required argument 'name'" in v.model_message


# --- the floor's text -------------------------------------------------------------------------------------------


def _wam(tool):
    m = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", tool)]
    return m.model_copy(update={"model_visible": True, "exposure_closure": []})


def test_missing_one_of_group_names_the_group(monkeypatch):
    kill = _wam("processes_kill")
    monkeypatch.setattr(ToolManifest, "unenforced", lambda self, enforced: [])
    reg = registry_of([kill], unproven=True)
    call = ToolCall.from_req(ToolCallReq(id="c1", name="processes_kill", args={}), kill)
    assert floor_refusal(call, reg) == (
        "missing_argument", "One of the arguments 'name', 'pid' of 'processes_kill' is required and was not given.")


def _enforced(reg):
    """No Pipeline binds the chain here: arg_validate enforces `inventory` (D13, D26), so the tool stays visible."""
    reg.bind_enforcers(["arg_validate"])
    return reg


def test_missing_guarded_arg_text():
    stop = _wam("services_stop")
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={}), stop)
    assert floor_refusal(call, _enforced(registry_of([stop]))) == (
        "missing_argument",
        "Argument 'name' of 'services_stop' is required and was not given; name exactly one service.")


def test_respelled_guarded_arg_is_still_a_wildcard_refusal():
    stop = _wam("services_stop")
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={"NAME": "x"}), stop)
    assert floor_refusal(call, _enforced(registry_of([stop])))[0] == "wildcard_target"


# --- the fault card ---------------------------------------------------------------------------------------------


def test_fault_card_says_validation_did_not_run():
    stop = _wam("services_stop")
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"}), stop)
    card = build_card(call, [Escalate("host_error:timeout")])
    assert card.reasons == (
        "Validation did not run (Gavel's argument check failed: host_error:timeout). Check the arguments yourself.",)
    assert build_card(call, [Escalate("destructive tool")]).reasons == ("destructive tool",)


# --- history-based checks ---------------------------------------------------------------------------------------


def _log(tmp_path, rows):
    """rows: (kind, payload, step_id)"""
    log = EventLog.create(tmp_path / "run")
    for kind, payload, step in rows:
        log.append(kind, payload, actor="harness", on_behalf_of="u", step_id=step)
    return log, HistoryView(log, log.blobs)


def _proposed(call_id, name, args, step):
    return (kinds.TOOL_PROPOSED, {"call_id": call_id, "name": name, "args": args, "args_hash": "h"}, step)


def _result(call_id, name, is_error, step):
    return (kinds.TOOL_RESULT, {"call_id": call_id, "name": name, "text": "t", "is_error": is_error,
                                "purpose": "model_call", "origin": "dispatched"}, step)


class _Rows:
    """The inventory the batch prefetched, as ArgValidate reads it (M6 D13): Spooler and Foo are exact names."""

    def cached_inventory(self, kind, step_id):
        return (InventoryRow("Spooler", "Print Spooler", "Running"), InventoryRow("Foo", "Foo", "Running"))


def _inventory_registry():
    """The real services manifests, whose `name` declares `inventory` (D13; R26), with arg_validate enforcing it."""
    wam = load_manifests(MANIFEST_ROOT)
    ms = [wam[("windows-admin-mcp", t)].model_copy(update={"model_visible": True, "exposure_closure": []})
          for t in ("services_get", "services_stop")]
    reg = registry_of(ms)
    reg.bind_enforcers(["arg_validate"])
    return reg


def _validator(reg):
    return ArgValidate(reg, executor=_Rows())


async def test_write_after_failed_read_denied(tmp_path):
    reg = _inventory_registry()
    _, hist = _log(tmp_path, [_proposed("c1", "services_get", {"name": "Spooler"}, "s1"), _result("c1", "services_get", True, "s1")])
    v = await _validator(reg).evaluate(_ctx(reg, "services_stop", {"name": "SPOOLER"}, history=hist, step_id="s2", call_id="c2"))
    assert isinstance(v, Deny) and v.reason == "write_after_failed_read"
    assert v.model_message == "your services_get of SPOOLER failed; read it again before changing it."
    assert v.finding["field"] == "name"
    assert failed_read_target(hist, reg, "services", "spooler") == "services_get"
    assert failed_read_target(hist, reg, "services", "other") is None
    assert failed_read_target(hist, reg, "other_category", "spooler") is None


async def test_write_after_failed_then_good_read_passes(tmp_path):
    reg = _inventory_registry()
    _, hist = _log(tmp_path, [
        _proposed("c1", "services_get", {"name": "Spooler"}, "s1"), _result("c1", "services_get", True, "s1"),
        _proposed("c2", "services_get", {"name": "Spooler"}, "s2"), _result("c2", "services_get", False, "s2"),
    ])
    assert await _validator(reg).evaluate(_ctx(reg, "services_stop", {"name": "Spooler"}, history=hist, step_id="s3")) is None


async def test_write_without_inventory_declaration_is_unchecked(tmp_path):
    reg = _registry()  # nothing declares inventory: the check is inert
    _, hist = _log(tmp_path, [_proposed("c1", "svc_get", {"name": "Spooler"}, "s1"), _result("c1", "svc_get", True, "s1")])
    assert await ArgValidate(reg).evaluate(_ctx(reg, "svc_stop", {"name": "Spooler"}, history=hist, step_id="s2")) is None


def _gavel_registry():
    ms = [ToolManifest(tool=t, server="gavel", risk="read", model_visible=True, category="core") for t in ("finish", "escalate")]
    ms.append(_manifest("services_get", "read", server="toy"))
    return registry_of(ms)


async def test_terminal_not_alone_denied(tmp_path):
    reg = _gavel_registry()
    _, hist = _log(tmp_path, [_proposed("c1", "finish", {"summary": "s"}, "s1"), _proposed("c2", "services_get", {}, "s1")])
    v = await ArgValidate(reg).evaluate(_ctx(reg, "finish", {"summary": "s"}, history=hist, step_id="s1"))
    assert isinstance(v, Deny) and v.reason == "terminal_not_alone"
    assert v.finding["reason"] == v.model_message
    # the other call is not touched; a terminal call alone, or one after an earlier step's calls, passes
    assert await ArgValidate(reg).evaluate(_ctx(reg, "services_get", {}, history=hist, step_id="s1", call_id="c2")) is None
    _, alone = _log(tmp_path / "x", [_proposed("c0", "services_get", {}, "s0"), _proposed("c1", "finish", {"summary": "s"}, "s1")])
    assert await ArgValidate(reg).evaluate(_ctx(reg, "finish", {"summary": "s"}, history=alone, step_id="s1")) is None


async def test_duplicate_call_ids_in_one_batch_keep_the_failed_read(tmp_path):
    """Ollama reuses call_0: two reads of one batch share an id, and the failed Spooler read must not be lost (I1)."""
    reg = _inventory_registry()
    _, hist = _log(tmp_path, [
        _proposed("call_0", "services_get", {"name": "Spooler"}, "s1"), _proposed("call_0", "services_get", {"name": "Foo"}, "s1"),
        _result("call_0", "services_get", True, "s1"), _result("call_0", "services_get", False, "s1"),
    ])
    v = await _validator(reg).evaluate(_ctx(reg, "services_stop", {"name": "Spooler"}, history=hist, step_id="s2"))
    assert isinstance(v, Deny) and v.reason == "write_after_failed_read"
    assert failed_read_target(hist, reg, "services", "foo") is None


async def test_failed_read_in_another_step_with_same_call_id_is_found(tmp_path):
    reg = _inventory_registry()
    _, hist = _log(tmp_path, [
        _proposed("call_0", "services_get", {"name": "Spooler"}, "s1"), _result("call_0", "services_get", True, "s1"),
        _proposed("call_0", "services_get", {"name": "Foo"}, "s2"), _result("call_0", "services_get", False, "s2"),
    ])
    v = await _validator(reg).evaluate(_ctx(reg, "services_stop", {"name": "Spooler"}, history=hist, step_id="s3"))
    assert isinstance(v, Deny) and v.reason == "write_after_failed_read"

"""M6b D7 (the D14 gap): error feedback names a tool as the model called it. A description overlay gives a tool an
alias; the loop maps a called alias to the canonical tool before any gate runs, and every model-facing text that names
the tool (ArgValidate's wrong_tool and write_after_failed_read, render's rule (b) lines, the floor's refusals) uses the
alias, a suggested sibling named by its alias too. With no alias every text and request is as before."""

from __future__ import annotations

import dataclasses

import pytest
from conftest import make_response
from fakes.inventory import PRINCIPAL, WAM, InventoryRig
from fakes.inventory import PROFILE as INVENTORY_PROFILE
from fakes.overlays import OVTEST, overlay_manifest_root

from gavel.approval.port import ApprovalDecision
from gavel.core import kinds
from gavel.core.render import minimal_args_view, render
from gavel.intercept.builtin.ledger_gate import LedgerGate
from gavel.intercept.contract import Hook, InterceptContext, ToolCall
from gavel.intercept.floor import floor_refusal
from gavel.models.base import ToolCallReq
from gavel.tools.manifest import ArgsRules

ALIASES = {"services_get": "find_service", "services_list": "list_services", "services_stop": "halt_service"}
CANONICAL = tuple(ALIASES)
P_DESCRIBE = INVENTORY_PROFILE.model_copy(update={"context_policy": INVENTORY_PROFILE.context_policy.model_copy(
    update={"failed_call_render": "describe"})})
REJECT = ApprovalDecision("reject", "human:x")


def _call(name: str, args: dict, id: str = "c1") -> ToolCallReq:
    return ToolCallReq(id=id, name=name, args=args)


def _rig(tmp_path, monkeypatch, script=(), aliased=True) -> InventoryRig:
    if aliased:
        monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", overlay_manifest_root(tmp_path, ALIASES))
    rig = InventoryRig(tmp_path / "rig", script=list(script), decisions=[REJECT])
    if aliased:
        rig.registry.overlay_profile = OVTEST
    return rig


def _model_results(rig) -> list[dict]:
    return [e.payload for e in rig.events(kinds.TOOL_RESULT) if e.payload.get("purpose", "model_call") == "model_call"]


def _first_step(events):
    cut = next(i for i, e in enumerate(events) if e.step_id == "step-2")
    return events[:cut]


def _no_canonical(text: str) -> None:
    assert not any(c in text for c in CANONICAL), text


def test_tool_call_req_dump_unchanged():
    keys = {"id", "name", "args", "raw_args", "parse_error"}
    plain = ToolCallReq(id="c", name="x", args={})
    called = ToolCallReq(id="c", name="x", args={}, name_as_called="y")
    assert set(plain.model_dump(mode="json")) == keys and set(called.model_dump(mode="json")) == keys
    assert plain.model_dump(mode="json") == called.model_dump(mode="json")
    copied = plain.model_copy(update={"name": "z", "name_as_called": "x"})
    assert copied.name_as_called == "x" and set(copied.model_dump(mode="json")) == keys


async def _wrong_tool_run(tmp_path, monkeypatch):
    rig = _rig(tmp_path, monkeypatch, [make_response(tool_calls=[_call("find_service", {"status": "Stopped"})]),
                                       make_response("done")])
    await rig.live("list the stopped services")
    return rig


async def test_wrong_tool_names_alias(tmp_path, monkeypatch):
    """F5: find_service {status} fails its own schema, and services_list is the one read sibling that fits."""
    rig = await _wrong_tool_run(tmp_path, monkeypatch)
    [res] = _model_results(rig)
    assert res["is_error"] and "'find_service'" in res["text"] and "list_services" in res["text"]
    _no_canonical(res["text"])
    [denied] = [e.payload for e in rig.events(kinds.DECISION_MADE) if e.payload.get("reason") == "wrong_tool"]
    assert denied["tool"] == "services_get"  # the record keeps the canonical name


async def test_not_run_names_alias(tmp_path, monkeypatch):
    rig = await _wrong_tool_run(tmp_path, monkeypatch)
    text = render(_first_step(rig.log.events), P_DESCRIBE, (), rig.log.blobs).request.messages[-1].text
    assert text.startswith("Gavel: your find_service call was not run")
    assert "list_services" in text
    _no_canonical(text)


def _edit(events, kind, **change):
    def fix(e):
        if e.kind != kind:
            return e
        return dataclasses.replace(e, payload={k: v for k, v in {**e.payload, **change}.items() if v is not None})
    return [fix(e) for e in events]


def _served(events, **change):
    """The model-call results hung off a tool.dispatched of their own step and call (as test_render_describe)."""
    out, base = [], max(e.seq for e in events) + 1
    for e in events:
        if e.kind == kinds.TOOL_RESULT and e.payload.get("purpose", "model_call") == "model_call":
            sent = dataclasses.replace(next(x for x in events if x.kind == kinds.TOOL_DISPATCHED), seq=base,
                                       step_id=e.step_id, payload={"purpose": "model_call", "call_id": e.payload["call_id"]})
            out += [sent, dataclasses.replace(e, parent_seq=base, payload={**e.payload, **change})]
            base += 1
        else:
            out.append(e)
    return out


@pytest.mark.parametrize(("served", "prefix"), [
    ({"origin": "dispatched"}, "Gavel: your find_service call failed; the server said: "),  # FAILED_DISPATCHED
    ({"origin": "harness"}, "Gavel: your find_service call failed; Gavel said: "),  # FAILED_GAVEL
    (None, "Gavel: your find_service call was not run; Gavel said: "),  # FAILED_HARNESS
])
async def test_failed_lines_name_alias(tmp_path, monkeypatch, served, prefix):
    rig = await _wrong_tool_run(tmp_path, monkeypatch)
    events = _edit(_first_step(rig.log.events), kinds.DECISION_MADE, finding=None)
    if served is not None:
        events = _served(events, text="it broke", **served)
    text = render(events, P_DESCRIBE, (), rig.log.blobs).request.messages[-1].text
    assert text.startswith(prefix)
    if served is not None:
        _no_canonical(text)


async def test_write_after_failed_read_names_alias(tmp_path, monkeypatch):
    rig = _rig(tmp_path, monkeypatch, [make_response(tool_calls=[_call("find_service", {"name": "Spool"})]),
                                       make_response(tool_calls=[_call("halt_service", {"name": "Spool"})]),
                                       make_response("done")])
    await rig.live("stop the spooler")
    [read, write] = _model_results(rig)
    assert read["is_error"] and write["is_error"]
    assert write["text"].startswith("your find_service of Spool failed")
    _no_canonical(write["text"])


def _floor_cases():
    def plain(registry):
        return True

    def read_only(registry):
        registry.mark_read_only_host()
        return True

    def guarded(registry):
        registry.impls[WAM] = "wam"
        return True

    def unavailable(registry):
        registry.available = lambda key: False
        return True

    def changed(registry):
        registry.pin_status = lambda key: "changed"
        return True

    def one_of(registry):  # the one_of form of the text: services_stop given a one_of group for the test
        key = (WAM, "services_stop")
        registry.manifests[key] = registry.manifests[key].model_copy(update={"args_rules": ArgsRules(one_of=["name", "pid"])})
        registry.available = lambda key: True
        return True

    def unresolved(registry):  # read-only, and the name resolves to no visible tool
        registry.mark_read_only_host()
        registry.resolve = lambda name: None
        return True

    return [  # (tool, alias, args, setup -> visible_only, reason, the text's fragment naming the tool)
        ("services_stop", "halt_service", {"name": "Spool*"}, plain, "wildcard_target", "of 'halt_service'"),
        ("services_stop", "halt_service", {}, plain, "missing_argument", "of 'halt_service'"),
        ("services_stop", "halt_service", {}, one_of, "missing_argument", "'name', 'pid' of 'halt_service'"),
        ("services_stop", "halt_service", {"name": "EventLog"}, plain, "critical_target", "run 'halt_service'"),
        ("services_stop", "halt_service", {"name": "Spooler"}, unavailable, "tool_not_available",
         "Tool 'halt_service' is not available."),
        ("services_stop", "halt_service", {"name": "Spooler"}, changed, "tool_definition_changed",
         "Tool 'halt_service' changed"),
        ("services_stop", "halt_service", {"name": "Spooler"}, unresolved, "read_only_host",
         "Tool 'halt_service' is not available here"),
        ("services_stop", "halt_service", {"name": "Spooler"}, lambda r: read_only(r) and False, "read_only_host",
         "'halt_service' changes the system"),
        ("services_get", "find_service", {"name": "Spo'oler"}, read_only, "read_only_host_arg", "of 'find_service'"),
        ("services_get", "find_service", {"name": "Spo'oler"}, guarded, "unsafe_arg", "of 'find_service'"),
    ]


@pytest.mark.parametrize(("tool", "alias", "args", "setup", "reason", "fragment"), _floor_cases())
async def test_floor_text_names_alias(tmp_path, monkeypatch, tool, alias, args, setup, reason, fragment):
    rig = _rig(tmp_path, monkeypatch)
    await rig.start()
    registry = rig.registry
    visible_only = setup(registry)
    manifest = registry.manifests[(WAM, tool)]
    call = ToolCall.from_req(ToolCallReq(id="c1", name=tool, args=args, name_as_called=alias), manifest)
    assert call.shown == alias
    refusal = floor_refusal(call, registry, visible_only=visible_only)
    assert refusal is not None and refusal[0] == reason
    assert fragment in refusal[1]
    assert f"'{tool}'" not in refusal[1]


async def test_no_alias_requests_byte_identical(tmp_path, monkeypatch):
    """No overlay: the call carries no name_as_called, and the texts are byte for byte what they were before D7. (The
    replay tests over the committed recordings are the rest of this check: they replay unchanged.)"""
    rig = _rig(tmp_path, monkeypatch, [make_response(tool_calls=[_call("services_get", {"status": "Stopped"})]),
                                       make_response("done")], aliased=False)
    await rig.live("list the stopped services")
    [proposed] = rig.events(kinds.TOOL_PROPOSED)
    assert "name_as_called" not in proposed.payload
    [res] = _model_results(rig)
    assert res["text"].endswith("'services_get' does not take these arguments; did you mean services_list?")
    text = render(_first_step(rig.log.events), P_DESCRIBE, (), rig.log.blobs).request.messages[-1].text
    assert text.startswith("Gavel: your services_get call was not run") and "services_list" in text
    assert ToolCall.from_req(_call("services_get", {}), rig.registry.manifests[(WAM, "services_get")]).shown == \
        "services_get"


async def _read_run(tmp_path, monkeypatch, name):
    rig = _rig(tmp_path, monkeypatch, [make_response(tool_calls=[_call(name, {"name": "Spooler"})]),
                                       make_response("done")], aliased=name != "services_get")
    await rig.live("read the spooler")
    [res] = _model_results(rig)
    assert not res["is_error"]
    return rig


@pytest.mark.parametrize(("name", "shown"), [("find_service", "find_service"), ("services_get", "services_get")])
async def test_result_lines_name_alias(tmp_path, monkeypatch, name, shown):
    """Successful results too: the text_fallback FALLBACK_RESULT line and the minimal view's "Result of" line name
    the call as made (the canonical name, byte for byte as before, when there is no alias)."""
    rig = await _read_run(tmp_path, monkeypatch, name)
    events = _first_step(rig.log.events)
    fallback = INVENTORY_PROFILE.model_copy(update={"tool_format": "text_fallback"})
    texts = [m.text for m in render(events, fallback, (), rig.log.blobs).request.messages]
    assert [t for t in texts if t.startswith("Gavel: result of ")] and \
        all(t.startswith(f"Gavel: result of {shown}: ") for t in texts if t.startswith("Gavel: result of "))
    msgs, seqs = minimal_args_view(rig.log.events, "step-2", ())
    lines = [m.text for m in msgs if m.text.startswith("Result of ")]
    assert seqs and len(lines) == 1 and lines[0].startswith(f"Result of {shown}:\n")
    if name == "find_service":
        _no_canonical("\n".join([t for t in texts if t.startswith("Gavel: result of ")] + lines))


class _OpenLedger:
    def open_for(self, server, name, args_hash):
        return object()


class _Executor:
    ledger = _OpenLedger()


@pytest.mark.parametrize(("alias", "shown"), [("halt_service", "halt_service"), (None, "services_stop")])
async def test_ledger_gate_names_alias(tmp_path, monkeypatch, alias, shown):
    rig = _rig(tmp_path, monkeypatch)
    manifest = rig.registry.manifests[(WAM, "services_stop")]
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"},
                                         name_as_called=alias), manifest)
    ctx = InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="step-1", seq=0, mode="live",
                           principal=PRINCIPAL, actor="model", on_behalf_of="tester", tool=call)
    verdict = await LedgerGate(_Executor()).evaluate(ctx)
    assert verdict.reason == "unknown_outcome_open"
    assert verdict.model_message.startswith(f"An earlier identical '{shown}' call has not been confirmed")


@pytest.mark.parametrize(("aliased", "read"), [(True, "find_service"), (False, "services_get")])
async def test_ledger_gate_names_the_read_by_its_alias(tmp_path, monkeypatch, aliased, read):
    """T5: the sibling read the open-outcome text suggests is named as the model sees it (the inverted alias map of
    the executor's registry), services_get byte for byte as before without an alias."""
    rig = _rig(tmp_path, monkeypatch, [make_response("done")], aliased=aliased)
    await rig.live("hello")  # the registry learns the server's tools from the run's tools/list
    manifest = rig.registry.manifests[(WAM, "services_stop")]
    call = ToolCall.from_req(ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"}), manifest)
    ctx = InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="step-1", seq=0, mode="live",
                           principal=PRINCIPAL, actor="model", on_behalf_of="tester", tool=call)

    class Executor:
        ledger = _OpenLedger()
        registry = rig.registry

    verdict = await LedgerGate(Executor()).evaluate(ctx)
    assert verdict.model_message.endswith(f"Read the current state with {read}, or call escalate.")
    if aliased:
        _no_canonical(verdict.model_message.replace("services_stop", ""))

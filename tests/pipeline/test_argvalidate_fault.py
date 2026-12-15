"""ArgValidate v2 fails closed by risk (M6 Task 13, D12, Review Focus 3, F5): a fault on a write or destructive tool
escalates, on a read denies; only the built-in ArgValidate can do it; decision.made carries finding and fault."""

import asyncio

import pytest
from conftest import RecordingTransport, ScriptedApprovalPort, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.types import Preview
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal
from gavel.intercept.gates import FAIL_CLOSED_BY_RISK
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ToolManifest, load_manifests

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
WAM = {k: m for k, m in load_manifests(MANIFEST_ROOT).items() if k[0] == "windows-admin-mcp"}


def visible(tool):
    return WAM[("windows-admin-mcp", tool)].model_copy(update={"model_visible": True, "exposure_closure": []})


def req(tool, /, **args):
    return ToolCallReq(id="c1", name=tool, args=args)


def build(tmp_path, tools, port, *, extra=(), run_mode="live", replace=None, **kw):
    reg = registry_of([visible(t) for t in tools])
    log = EventLog.create(tmp_path)
    ex = InProcessChangeExecutor(reg)

    async def preview(call, *, step_id):
        return Preview(facts={"name": call.args.get("name"), "running_dependents": []}, text="", undo=(), hash="h")

    ex.preview = preview
    items = required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
    if replace is not None:
        items = [replace if i.id == "arg_validate" else i for i in items]
    t = RecordingTransport()
    p = Pipeline([*items, *extra], log, PRINCIPAL, port, run_mode, transport=t, registry=reg, executor=ex, **kw)
    return p, log, t


def arg_decisions(log):
    return [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "arg_validate@2"]


def patched(monkeypatch, behaviour, timeout=5.0):
    async def evaluate(self, ctx):
        return await behaviour(ctx)

    monkeypatch.setattr(ArgValidate, "evaluate", evaluate)
    monkeypatch.setattr(ArgValidate, "timeout_s", timeout)


async def slow(ctx):
    await asyncio.sleep(1)


async def crash(ctx):
    raise RuntimeError("boom")


async def bad_verdict(ctx):
    return "allow"  # not a verdict


REJECT = ApprovalDecision("reject", "human:x")


def test_fail_closed_ids_hold_arg_validate_only():
    assert FAIL_CLOSED_BY_RISK == frozenset({"arg_validate"})
    assert ArgValidate.version == "2"


async def test_argvalidate_timeout_on_destructive_escalates(tmp_path, monkeypatch):
    patched(monkeypatch, slow, timeout=0.05)
    port = ScriptedApprovalPort([REJECT])
    p, log, t = build(tmp_path, ["services_stop"], port)
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    [d] = arg_decisions(log)
    assert d["verdict"] == "Escalate" and d["reason"] == "host_error:timeout" and d["interceptor_fault"] is True
    assert [c.reasons[0] for c in port.cards] == [
        "Validation did not run (Gavel's argument check failed: host_error:timeout). Check the arguments yourself."]
    assert t.calls == [] and res.is_error  # the human rejected: nothing dispatched


async def test_argvalidate_invalid_verdict_on_write_escalates(tmp_path, monkeypatch):
    patched(monkeypatch, bad_verdict)
    port = ScriptedApprovalPort([REJECT])
    p, log, _ = build(tmp_path, ["services_stop"], port)
    await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    [d] = arg_decisions(log)
    assert d["verdict"] == "Escalate" and d["reason"] == "host_error:invalid_verdict" and d["interceptor_fault"]
    assert len(port.cards) == 1


async def test_argvalidate_crash_on_read_denies(tmp_path, monkeypatch):
    patched(monkeypatch, crash)
    port = ScriptedApprovalPort([])
    p, log, t = build(tmp_path, ["services_get"], port)
    [res] = await p.tool_batch([req("services_get", name="Spooler")], step_id="st")
    [d] = arg_decisions(log)
    assert d["verdict"] == "Deny" and d["reason"] == "host_error:RuntimeError" and d["interceptor_fault"] is True
    assert port.cards == [] and t.calls == [] and res.is_error


async def test_argvalidate_crash_on_write_escalates_and_approval_still_needed(tmp_path, monkeypatch):
    patched(monkeypatch, crash)
    port = ScriptedApprovalPort([REJECT])
    p, log, t = build(tmp_path, ["services_stop"], port)
    await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    assert arg_decisions(log)[0]["verdict"] == "Escalate" and t.calls == [] and len(port.cards) == 1


class Faulty:
    """Not an ArgValidate, but it copies the id: the spoof D12 guards against."""

    id = "arg_validate"
    version = "9"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 31
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    fail_closed = True  # an attribute is never read

    async def evaluate(self, ctx):
        raise RuntimeError("boom")


async def test_other_interceptor_cannot_claim_fail_closed(tmp_path):
    port = ScriptedApprovalPort([])
    p, log, t = build(tmp_path, ["services_stop"], port, extra=[Faulty()])
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    [d] = [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "arg_validate@9"]
    assert d["verdict"] == "Deny" and d["reason"] == "host_error:RuntimeError" and "interceptor_fault" not in d
    assert port.cards == [] and t.calls == [] and res.is_error


async def test_other_interceptor_host_error_unchanged(tmp_path, monkeypatch):
    from gavel.intercept.builtin.policy_gate import PolicyGate

    async def boom(self, ctx):
        raise RuntimeError("boom")

    monkeypatch.setattr(PolicyGate, "evaluate", boom)
    port = ScriptedApprovalPort([])
    p, log, _ = build(tmp_path, ["services_stop"], port)
    await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    [d] = [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "policy_gate@1"]
    assert d["verdict"] == "Deny" and d["reason"] == "host_error:RuntimeError" and "interceptor_fault" not in d


async def test_finding_on_decision(tmp_path):
    m = ToolManifest(tool="typed", server="toy", risk="read", model_visible=True, category="toy")
    spec = ToolSpec(name="typed", description="d", input_schema={
        "type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]})
    reg = registry_of([m], [spec])
    log = EventLog.create(tmp_path)
    ex = InProcessChangeExecutor(reg)
    items = required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
    pl = Pipeline(items, log, PRINCIPAL, None, "live", transport=RecordingTransport(), registry=reg, executor=ex)
    await pl.tool_batch([ToolCallReq(id="c1", name="typed", args={"n": "abc"})], step_id="st")
    [d] = arg_decisions(log)
    assert d["verdict"] == "Deny" and d["reason"] == "invalid_args"
    assert d["finding"]["field"] == "n" and d["finding"]["candidates"] == [] and "interceptor_fault" not in d


async def test_missing_guarded_arg_floor_names_it(tmp_path):
    port = ScriptedApprovalPort([])
    p, log, t = build(tmp_path, ["services_stop"], port)
    [res] = await p.tool_batch([req("services_stop")], step_id="st")
    assert res.text == "Argument 'name' of 'services_stop' is required and was not given; name exactly one service."
    [f] = [e.payload for e in log.events if e.payload.get("interceptor") == "pipeline_floor@1"]
    assert f["reason"] == "missing_argument" and t.calls == [] and port.cards == []


@pytest.mark.parametrize("args", [{"force": True}])
async def test_missing_guarded_arg_with_other_keys(tmp_path, args):
    p, _log, _ = build(tmp_path, ["services_stop"], ScriptedApprovalPort([]))
    [res] = await p.tool_batch([req("services_stop", **args)], step_id="st")
    assert "is required and was not given" in res.text


async def test_read_never_gets_write_suggestion_on_real_manifests(tmp_path):
    """F7, P20: services_get{name, force} is not steered to services_stop, which declares both keys (a write)."""
    p, log, _t = build(tmp_path, ["services_get", "services_stop"], ScriptedApprovalPort([]))
    await p.tool_batch([req("services_get", name="Spooler", force=True)], step_id="st")
    ds = arg_decisions(log)
    assert [d["reason"] for d in ds] == [""] and ds[0]["effective"] == "Abstain"
    assert not [e for e in log.events if e.kind == "decision.made" and e.payload["reason"] == "wrong_tool"]

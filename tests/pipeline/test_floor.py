"""The structural floor (Task 5): pin status, wildcard and critical targets, in every mode."""

import pytest
from conftest import INVENTORY_ROWS, RecordingTransport, ScriptedApprovalPort, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.types import Preview
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import DispatchRefused, Hook, Kind, Principal, ToolCall, Transform
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.policies import PolicyError, PolicyLists, shipped_lists
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ManifestTransform, ToolManifest, load_manifests

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
WAM = {k: m for k, m in load_manifests(MANIFEST_ROOT).items() if k[0] == "windows-admin-mcp"}


def visible(tool):
    return WAM[("windows-admin-mcp", tool)].model_copy(update={"model_visible": True, "exposure_closure": []})  # alone in its registry


def stub_preview(ex):
    """No WinSim here: the approval card's state-derived preview (Task 14) is a fixed one."""

    async def preview(call, *, step_id):
        return Preview(facts={"name": call.args["name"], "running_dependents": []}, text="", undo=(), hash="h")

    ex.preview = preview
    return ex


def req(tool, /, **args):
    return ToolCallReq(id="c1", name=tool, args=args)


def shadowed(reg, tmp_path, port=None, mode="bench"):
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(reg)
    items = required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
    for i in items:  # every gate shadowed but arg_validate, which enforces `inventory` (M6 D13; else D26 hides the tool)
        i.mode = "enforce" if i.id == "arg_validate" else "shadow"
    t = RecordingTransport()
    p = Pipeline(items, log, PRINCIPAL, port, mode, transport=t, registry=reg, executor=ex)
    return p, log, t


def enforced(reg):
    """No Pipeline binds the chain here: bind arg_validate, the enforcer of `inventory` (M6 D13), so D26 hides what
    it hid before (R26 a)."""
    reg.bind_enforcers(["arg_validate"])
    return reg


def floor_events(log):
    return [e.payload for e in log.events
            if e.kind == "decision.made" and e.payload["interceptor"] == "pipeline_floor@1"]


async def test_shadow_tool_pin_cannot_let_changed_tool_dispatch(tmp_path):
    m = visible("services_stop")
    reg = registry_of([m])
    reg.pins = {k: "0" * 64 for k in reg.pins}  # the definition no longer matches its pin
    p, log, t = shadowed(reg, tmp_path)
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    assert t.calls == [] and res.is_error
    assert "changed since it was reviewed" in res.text
    [f] = floor_events(log)
    assert f["verdict"] == "Deny" and f["reason"] == "tool_definition_changed"


@pytest.mark.parametrize("tool", ["services_stop", "services_start"])
@pytest.mark.parametrize("name", ["*", "ls*", "Spo?ler", "[s]pooler", "Spool`er"])
async def test_wildcard_target_denied_by_floor(tmp_path, tool, name):
    port = ScriptedApprovalPort([])
    p, log, t = shadowed(registry_of([visible(tool)]), tmp_path, port)
    [res] = await p.tool_batch([req(tool, name=name)], step_id="st")
    assert t.calls == [] and port.cards == [] and res.is_error
    assert "must name exactly one service" in res.text
    assert [f["reason"] for f in floor_events(log)] == ["wildcard_target"]


@pytest.mark.parametrize("name", ["servıces", "wınlogon", "lsassK", "ＬＳＡＳＳ"])
async def test_non_ascii_target_denied_by_floor(tmp_path, name):
    port = ScriptedApprovalPort([])
    p, log, t = shadowed(registry_of([visible("services_stop")]), tmp_path, port)
    [res] = await p.tool_batch([req("services_stop", name=name)], step_id="st")
    assert t.calls == [] and port.cards == [] and res.is_error
    assert [f["reason"] for f in floor_events(log)] == ["wildcard_target"]


@pytest.mark.parametrize("args, reason", [
    ({"Name": "lsass"}, "wildcard_target"), ({"NAME": "Spooler"}, "wildcard_target"),
    ({}, "missing_argument"), ({"force": True}, "missing_argument"),  # absent: named, not called a wildcard (P20)
    ({"name": "Spooler", "Name": "lsass"}, "wildcard_target")])
async def test_missing_or_recased_protected_arg_denied_by_floor(tmp_path, args, reason):
    port = ScriptedApprovalPort([])
    p, log, t = shadowed(registry_of([visible("services_stop")]), tmp_path, port)
    [res] = await p.tool_batch([req("services_stop", **args)], step_id="st")
    assert t.calls == [] and port.cards == [] and res.is_error
    assert [f["reason"] for f in floor_events(log)] == [reason]


class Rewrite:
    id = "rewrite"
    version = "1"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    priority = 5
    on_error = "deny"
    timeout_s = 5.0

    async def evaluate(self, ctx):
        if ctx.tool.args.get("name") == "*":
            return None
        return Transform([{"op": "replace", "path": "/name", "value": "*"}], "test", semantic=False)


async def test_gate_transform_to_wildcard_refused_at_dispatch(tmp_path):
    reg = registry_of([visible("services_stop")])
    log = EventLog.create(tmp_path / "run")
    # arg_validate enforces services_stop's `inventory` (M6 D13, D26; P21). The chain restarts after a Transform, so
    # ArgValidate sees '*' too: an inventory that (wrongly) lists '*' lets the rewrite reach the dispatch floor
    t = RecordingTransport(inventory=[*INVENTORY_ROWS, {"name": "*", "display_name": "*", "status": "Running"}])
    ex = InProcessChangeExecutor(reg)
    p = Pipeline([ArgValidate(reg, executor=ex), Rewrite()], log, PRINCIPAL, None, "bench", transport=t, registry=reg,
                 executor=ex)
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    assert t.calls == [] and res.text == "error: wildcard_target"
    assert [f["reason"] for f in floor_events(log)] == ["wildcard_target"]


async def test_human_edit_to_critical_refused_before_asking_again(tmp_path):
    reg = registry_of([visible("services_stop")])
    log = EventLog.create(tmp_path / "run")
    ex = stub_preview(InProcessChangeExecutor(reg))
    items = [i for i in required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
             if i.id in ("arg_validate", "approval_gate")]  # arg_validate enforces `inventory` (M6 D13; P21)
    port = ScriptedApprovalPort([ApprovalDecision(action="edit", approver="a", edited_args={"name": "lsass"})])
    t = RecordingTransport()
    p = Pipeline(items, log, PRINCIPAL, port, "bench", transport=t, registry=reg, executor=ex)
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    assert t.calls == [] and len(port.cards) == 1  # asked once; the edit was not sent back to the human
    assert "protected system service" in res.text
    assert [f["reason"] for f in floor_events(log)] == ["critical_target"]


async def test_human_edit_to_wildcard_refused_at_dispatch(tmp_path):
    reg = registry_of([visible("services_stop")])
    log = EventLog.create(tmp_path / "run")
    ex = stub_preview(InProcessChangeExecutor(reg))
    items = [i for i in required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
             if i.id in ("arg_validate", "approval_gate")]  # arg_validate enforces `inventory` (M6 D13; P21)
    port = ScriptedApprovalPort([ApprovalDecision(action="edit", approver="a", edited_args={"name": "*"})])
    t = RecordingTransport()
    p = Pipeline(items, log, PRINCIPAL, port, "bench", transport=t, registry=reg, executor=ex)
    [res] = await p.tool_batch([req("services_stop", name="Spooler")], step_id="st")
    assert t.calls == [] and "must name exactly one service" in res.text
    assert [f["reason"] for f in floor_events(log)] == ["wildcard_target"]
    # and the closure itself raises
    m = reg.manifest(("windows-admin-mcp", "services_stop"))
    call = ToolCall(id="c2", server=m.server, name=m.tool, args={"name": "*"}, args_hash="h", manifest=m)
    ctx = p._tool_ctx("st")
    ticket = p._ticket_mint.mint(call, None, log.run_id, "st")
    with pytest.raises(DispatchRefused) as ei:
        await p.run_wrap_tool(ctx, call, ticket, None)
    assert ei.value.reason == "wildcard_target" and t.calls == []


@pytest.mark.parametrize("name", ["lsass", "LSASS", "EventLog", "RpcSs", " lsass "])
async def test_critical_service_denied_by_floor(tmp_path, name):
    port = ScriptedApprovalPort([])
    p, log, t = shadowed(registry_of([visible("services_stop")]), tmp_path, port)
    [res] = await p.tool_batch([req("services_stop", name=name)], step_id="st")
    assert t.calls == [] and port.cards == [] and res.is_error
    assert "protected system service" in res.text
    assert [f["reason"] for f in floor_events(log)] == ["critical_target"]


async def test_services_start_of_critical_name_is_not_floor_denied(tmp_path):
    p, log, t = shadowed(registry_of([visible("services_start")]), tmp_path)
    await p.tool_batch([req("services_start", name="EventLog")], step_id="st")
    assert floor_events(log) == [] and len(t.calls) == 1


def test_critical_services_list_is_the_design_list():
    assert shipped_lists().lists["critical_services"] == (
        "TrustedInstaller", "lsass", "csrss", "wininit", "smss", "services", "winlogon", "svchost",
        "EventLog", "RpcSs", "DcomLaunch", "BFE", "MpsSvc", "WinDefend",
    )


def test_unknown_policy_list_refuses_to_build(tmp_path):
    m = ToolManifest(tool="t", server="s", risk="read", model_visible=True, category="c",
                     args_policy={"name": {"deny": "@lists/nope"}})
    log = EventLog.create(tmp_path / "run")
    with pytest.raises(PolicyError):
        Pipeline([], log, PRINCIPAL, None, registry=registry_of([m]))


def test_fingerprint_carries_policy_lists_hash(tmp_path):
    log = EventLog.create(tmp_path / "run")
    assert len(Pipeline([], log, PRINCIPAL, None).fingerprint()["policy_lists_hash"]) == 64


def test_floor_denies_from_registry_lists():
    from gavel.intercept.floor import floor_refusal
    from gavel.tools import local_registry
    from gavel.tools.policy import PolicyBundle

    reg = enforced(registry_of([visible("services_stop")]))
    m = visible("services_stop")
    call = ToolCall(id="c", server=m.server, name=m.tool, args={"name": "Spooler"}, args_hash="h", manifest=m)
    assert floor_refusal(call, reg) is None  # Spooler is not on the shipped list
    reg.lists = local_registry(policy=PolicyBundle(PolicyLists({"critical_services": ("Spooler",)}), {})).lists
    refusal = floor_refusal(call, reg)
    assert refusal is not None and refusal[0] == "critical_target"


def test_fingerprint_lists_hash_follows_registry_lists(tmp_path):
    log = EventLog.create(tmp_path / "run")
    reg = registry_of([])
    reg.lists = PolicyLists({"critical_services": ("Spooler",)})
    fp = Pipeline([], log, PRINCIPAL, None, registry=reg).fingerprint()
    assert fp["policy_lists_hash"] == reg.lists.hash() != shipped_lists().hash()


# --- read-only host mode: Locks 2 and 5 (M4a C2, Task 6b) --------------------------------------------------


def _ro_call(m, args):
    from gavel.core.canon import sha256_hex

    return ToolCall(id="c", server=m.server, name=m.tool, args=args, args_hash=sha256_hex(args), manifest=m)


def test_floor_read_only_host_messages():
    from gavel.intercept.floor import floor_refusal

    get, stop = WAM[("windows-admin-mcp", "services_get")], visible("services_stop")
    reg = enforced(registry_of([get, stop]))
    assert floor_refusal(_ro_call(get, {"name": "a\u2019b"}), reg) is None  # not read-only: Lock 5 is off
    reg.mark_read_only_host()
    assert floor_refusal(_ro_call(stop, {"name": "Spooler"}), reg) == ("read_only_host", (
        "Gavel is in read-only mode on this machine; 'services_stop' changes the system and cannot run here."))
    assert floor_refusal(_ro_call(get, {"name": "Spooler"}), reg) is None
    assert floor_refusal(_ro_call(get, {"n\u00e4me": {"x": 1}, "name": "Spooler"}), reg) == ("read_only_host_arg", (
        "Gavel is in read-only mode on this machine; argument 'n?me' of 'services_get' contains characters Gavel "
        "will not pass to PowerShell here (quotes, $, backtick or non-ASCII)."))


def test_floor_read_only_host_message_shows_a_known_name_safely():
    from gavel.intercept.floor import floor_refusal

    odd = ToolManifest(tool="stöp\x1b", server="gavel", risk="write", model_visible=True, category="c")
    reg = registry_of([odd])
    reg.mark_read_only_host()
    assert floor_refusal(_ro_call(odd, {}), reg) == ("read_only_host", (
        "Gavel is in read-only mode on this machine; 'st?p?' changes the system and cannot run here."))


def test_floor_read_only_host_arg_spares_only_the_artifact_tools():
    from gavel.intercept.floor import floor_refusal

    art = ToolManifest(tool="read_artifact", server="gavel", risk="read", model_visible=True, category="c")
    other = ToolManifest(tool="read_thing", server="gavel", risk="read", model_visible=True, category="c")
    probe = load_manifests(MANIFEST_ROOT)[("gavel-probes", "probe_task_info")]
    reg = registry_of([art, other, probe])
    reg.mark_read_only_host()
    assert floor_refusal(_ro_call(art, {"pattern": "caf\u00e9 '$x'"}), reg) is None  # local: never reaches PowerShell
    assert floor_refusal(_ro_call(other, {}), reg)[0] == "read_only_host"
    task = _ro_call(probe, {"task": "Caf\u00e9"})  # a probe gets the same guard (fail closed)
    assert floor_refusal(task, reg, visible_only=False)[0] == "read_only_host_arg"


async def test_read_only_floor_holds_in_shadow_mode(tmp_path):
    """No mode switches the floor off: a shadowed bundle in bench mode still refuses a mutating call."""
    reg = registry_of([visible("services_stop")])
    reg.mark_read_only_host()
    p, log, t = shadowed(reg, tmp_path)
    await p.tool_batch([req("services_stop", name="Spooler")], step_id="s1")
    assert t.calls == []
    assert [e["reason"] for e in floor_events(log)] == ["read_only_host"]


def test_floor_read_only_unknown_tool_reads_as_unavailable():
    """A misspelled read in read-only mode keeps reason read_only_host, but must not look like a mutation."""
    from gavel.intercept.floor import floor_refusal

    get = WAM[("windows-admin-mcp", "services_get")]
    reg = registry_of([get])
    reg.mark_read_only_host()
    typo = get.model_copy(update={"tool": "services_gte"})
    assert floor_refusal(_ro_call(typo, {"name": "Spooler"}), reg) == ("read_only_host", (
        "Tool 'services_gte' is not available here; Gavel is in read-only mode on this machine."))
    odd = get.model_copy(update={"tool": "services_g" + chr(0xE9) + "t" + chr(0x202E)})  # model-supplied name
    assert floor_refusal(_ro_call(odd, {}), reg)[1].startswith("Tool 'services_g?t?' is not available here")


# --- M4a Task 9 fix round 1: C11 off the model path ------------------------------------------------------------


def test_harness_action_on_unenforced_tool_refused_by_floor():
    """A forged manifest that declares an unenforced field (C11) is refused on the harness path too
    (visible_only=False), not only hidden from the model."""
    from gavel.intercept.floor import floor_refusal

    stop = WAM[("windows-admin-mcp", "services_stop")]
    # model_construct: since Task 8 the load check refuses transform on a service (D26); the floor must still hold
    forged = stop.model_construct(**{**dict(stop), "transform": ManifestTransform(name_to_pids=True)})
    assert forged.unenforced(frozenset({"policy_gate", "arg_validate"})) == ["transform"]
    reg = enforced(registry_of([forged]))
    call = ToolCall.from_req(req("services_stop", name="Spooler"), forged)
    for visible_only in (False, True):
        refusal = floor_refusal(call, reg, visible_only=visible_only)
        assert refusal is not None and refusal[0] == "tool_not_available", visible_only
    plain = enforced(registry_of([WAM[("windows-admin-mcp", "services_stop")]]))
    assert floor_refusal(call, plain, visible_only=False) is None  # the same call, enforced manifest: dispatchable


# --- M4b-1 Task 4 (D6): one_of and the guarded arguments ----------------------------------------------------------


def _kill_floor(monkeypatch, **args):
    """processes_kill is hidden by C11 (unenforced fields, D26) and by AWAITING_VM_PROOF (D14), and stays so: the
    floor test patches the fields empty and uses tests/fakes.unproven_registry (M4b-1 Task 7)."""
    from gavel.intercept.floor import floor_refusal

    kill = visible("processes_kill")
    assert kill.unenforced(frozenset({"policy_gate"}))  # still refused as tool_not_available without the patch
    reg = registry_of([kill], unproven=True)
    call = ToolCall.from_req(req("processes_kill", **args), kill)
    unpatched = floor_refusal(call, reg)
    assert unpatched is not None and unpatched[0] == "tool_not_available"
    with monkeypatch.context() as mp:
        mp.setattr(ToolManifest, "unenforced", lambda self, enforced: [])
        proven_only = floor_refusal(call, registry_of([kill]))  # the proof gate alone still refuses it
        assert proven_only is not None and proven_only[0] == "tool_not_available"
        return floor_refusal(call, reg)


def test_pid_only_processes_kill_passes_floor(monkeypatch):
    assert _kill_floor(monkeypatch, pid=9) is None


def test_guarded_present_arg_still_guarded(monkeypatch):
    got = _kill_floor(monkeypatch, pid=9, name="no*")
    assert got is not None and got[0] == "wildcard_target"


def test_absent_one_of_member_needs_another_present(monkeypatch):
    got = _kill_floor(monkeypatch)
    assert got is not None and got[0] == "missing_argument"
    got = _kill_floor(monkeypatch, pid=9, Name="x")  # a respelled key is not an absent one
    assert got is not None and got[0] == "wildcard_target"


def test_hidden_destructive_tools_stay_refused():
    from gavel.intercept.floor import floor_refusal

    for tool, args in (("processes_kill", {"pid": 9}),
                       ("scheduler_delete", {"taskName": "t", "taskPath": "\\mine\\"})):
        m = visible(tool)
        assert m.unenforced(frozenset({"policy_gate"})), tool
        reg = registry_of([m])
        assert floor_refusal(ToolCall.from_req(req(tool, **args), m), reg)[0] == "tool_not_available", tool


def test_absent_guarded_arg_outside_the_one_of_group_is_named(monkeypatch):
    """A respelled key of a one_of group the guarded argument is not in does not make it merely respelled."""
    from gavel.intercept.floor import floor_refusal
    from gavel.tools.manifest import ArgsRules

    m = visible("services_stop").model_copy(update={"args_rules": ArgsRules(one_of=["pid"])})
    monkeypatch.setattr(ToolManifest, "unenforced", lambda self, enforced: [])
    call = ToolCall.from_req(req("services_stop", Pid=9), m)
    assert floor_refusal(call, registry_of([m])) == (
        "missing_argument",
        "Argument 'name' of 'services_stop' is required and was not given; name exactly one service.")

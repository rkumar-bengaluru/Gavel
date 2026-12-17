
import pytest
from conftest import RecordingTransport

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.manifest_gate import ManifestGate
from gavel.intercept.builtin.tool_pin import ToolPin
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, ToolCall
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq, ToolSpec
from gavel.tools.manifest import ToolManifest
from gavel.tools.registry import DuplicateVisibleTool, ToolDefinition, ToolRegistry, pins_from_definitions

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


def man(tool, server="s", *, visible=True, risk="read"):
    return ToolManifest(tool=tool, server=server, risk=risk, model_visible=visible, category="c")


def defn(tool, server="s", schema=None, desc="d", annotations=None):
    return ToolDefinition(server, tool, desc, schema or {"type": "object"}, annotations)


def build(manifests, defs):
    reg = ToolRegistry({(m.server, m.tool): m for m in manifests}, pins_from_definitions(defs))
    for s in sorted({d.server for d in defs}):
        reg.set_definitions(s, [d for d in defs if d.server == s], impl="local")
    return reg


def test_definition_pin_hash_covers_four_fields_and_null_annotations():
    d = defn("t", schema={"type": "object", "$schema": "x"}, desc="hello")
    assert d.pin_hash() == sha256_hex(
        {"name": "t", "description": "hello", "inputSchema": {"type": "object", "$schema": "x"}, "annotations": None}
    )
    assert defn("t", annotations={"readOnlyHint": True}).pin_hash() != defn("t").pin_hash()
    spec = ToolSpec(name="t", description="d", input_schema={"type": "object"})
    assert ToolDefinition.from_spec("s", spec) == defn("t")


def test_clash_hides_both_names():
    reg = build([man("x", "a"), man("x", "b"), man("y", "a")], [defn("x", "a"), defn("x", "b"), defn("y", "a")])
    assert reg.clashes() == ["x"]
    assert reg.visible() == {"y": ("a", "y")}
    assert reg.resolve("x") is None
    assert [s.name for s in reg.specs()] == ["y"]
    with pytest.raises(DuplicateVisibleTool) as ei:
        reg.check_unique()
    assert ei.value.names == ["x"]


def test_unique_names_pass_check():
    build([man("x", "a"), man("y", "b")], [defn("x", "a"), defn("y", "b")]).check_unique()


def test_hidden_or_definitionless_or_unpinned_tool_not_visible():
    ms = [man("shown"), man("hidden", visible=False), man("nodef"), man("unpinned")]
    reg = build(ms, [defn("shown"), defn("hidden"), defn("unpinned")])
    reg.pins.pop(("s", "unpinned"))
    assert reg.visible() == {"shown": ("s", "shown")}
    assert reg.pin_status(("s", "unpinned")) == "unpinned"
    assert reg.pin_status(("s", "nodef")) == "unpinned"
    assert reg.pin_status(("s", "shown")) == "ok"
    assert reg.resolve("hidden") is None and reg.resolve("nodef") is None
    assert [s.name for s in reg.specs()] == ["shown"]


def test_changed_definition_not_offered_but_still_resolves():
    reg = build([man("t")], [defn("t")])
    reg.set_definitions("s", [defn("t", desc="changed")], impl="local")
    assert reg.pin_status(("s", "t")) == "changed"
    assert reg.visible() == {} and reg.specs() == []
    assert reg.resolve("t") == (("s", "t"), man("t"))  # C9: ToolPin, not the floor, must deny it


def test_manifest_lookup_by_key_includes_hidden():
    reg = build([man("secret", visible=False)], [])
    assert reg.manifest(("s", "secret")).model_visible is False
    assert reg.manifest(("s", "nope")) is None


def test_set_definitions_replaces_only_that_server():
    reg = build([man("a", "one"), man("b", "two")], [defn("a", "one"), defn("b", "two")])
    reg.set_definitions("one", [defn("a2", "one")], impl="local")
    assert sorted(reg.definitions) == [("one", "a2"), ("two", "b")]


def test_bundle_hash_stable_and_order_independent():
    m1, m2 = man("a"), man("b", "t")
    r1 = ToolRegistry({("s", "a"): m1, ("t", "b"): m2}, {})
    r2 = ToolRegistry({("t", "b"): m2, ("s", "a"): m1}, {})
    assert r1.bundle_hash() == r2.bundle_hash()
    assert r1.bundle_hash() == r1.bundle_hash()
    r3 = ToolRegistry({("s", "a"): man("a", risk="write"), ("t", "b"): m2}, {})
    assert r3.bundle_hash() != r1.bundle_hash()


def test_pins_hash_order_independent_and_sensitive():
    r1 = ToolRegistry({}, {("s", "a"): "h1", ("s", "b"): "h2"})
    r2 = ToolRegistry({}, {("s", "b"): "h2", ("s", "a"): "h1"})
    assert r1.pins_hash() == r2.pins_hash()
    assert ToolRegistry({}, {("s", "a"): "h1", ("s", "b"): "h3"}).pins_hash() != r1.pins_hash()


def test_specs_strip_dollar_schema_but_pin_keeps_it():
    schema = {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "properties": {}}
    d = defn("t", schema=schema)
    reg = build([man("t"), man("a")], [d, defn("a")])
    assert [s.name for s in reg.specs()] == ["a", "t"]  # sorted by name
    spec = next(s for s in reg.specs() if s.name == "t")
    assert "$schema" not in spec.input_schema and spec.input_schema["type"] == "object"
    assert reg.definitions[("s", "t")].input_schema["$schema"] == schema["$schema"]
    assert reg.pin_status(("s", "t")) == "ok"
    assert d.pin_hash() == sha256_hex(
        {"name": "t", "description": "d", "inputSchema": schema, "annotations": None}
    )


def test_gates_share_registry():
    reg = build([man("t")], [defn("t")])
    ex = InProcessChangeExecutor(reg)
    ics = required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex)
    gates = {i.id: i for i in ics}
    for gid in ("manifest_gate", "tool_pin", "arg_validate", "approval_gate"):
        assert gates[gid].registry is reg
    assert isinstance(gates["manifest_gate"], ManifestGate)
    assert isinstance(gates["tool_pin"], ToolPin)
    assert isinstance(gates["arg_validate"], ArgValidate)
    assert isinstance(gates["approval_gate"], ApprovalGate)


def test_pipeline_holds_the_same_registry_as_the_gates(tmp_path):
    reg = build([man("t")], [defn("t")])
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(reg)
    ics = required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex)
    p = Pipeline(ics, log, PRINCIPAL, None, registry=reg, executor=ex)
    assert p.registry is reg and next(i for i in p.interceptors if i.id == "manifest_gate").registry is p.registry
    assert p.specs == tuple(reg.specs())


async def test_arg_validate_coerces_number_strings(tmp_path):
    schema = {"type": "object", "properties": {"x": {"type": "number"}}, "required": ["x"]}
    reg = build([man("t")], [defn("t", schema=schema)])
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, transport=t, executor=ex)
    await p.tool_batch([ToolCallReq(id="a", name="t", args={"x": "2.5"})], step_id="st")
    assert t.calls == [("s", "t", {"x": 2.5})]
    [ev] = [e.payload for e in log.events if e.kind == "args.transformed"]
    assert (ev["reason"], ev["before"], ev["after"]) == ("syntactic_coercion", {"x": "2.5"}, {"x": 2.5})


@pytest.mark.parametrize(
    "value", ["1" * 400 + ".5", "9" * 400, "9007199254740993", "2.5" + chr(10), "7" + chr(10), "-9007199254740993"]
)
async def test_unsafe_or_malformed_number_strings_are_not_coerced(tmp_path, value):
    schema = {"type": "object", "properties": {"x": {"type": "number"}, "n": {"type": "integer"}}}
    reg = build([man("t")], [defn("t", schema=schema)])
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, transport=t, executor=ex)
    for arg in ("x", "n"):
        [res] = await p.tool_batch([ToolCallReq(id=f"a{arg}", name="t", args={arg: value})], step_id="st")
        assert res.is_error
    assert t.calls == []
    reasons = [e.payload["reason"] for e in log.events if e.kind == "decision.made" and e.payload["verdict"] == "Deny"]
    assert reasons == ["invalid_args"] * 2


def test_registry_rejects_misfiled_manifest():
    with pytest.raises(ValueError, match="does not match"):
        ToolRegistry({("other", "t"): man("t")}, {})
    with pytest.raises(ValueError):
        ToolRegistry({("s", "other"): man("t")}, {})


def test_cli_duplicate_visible_names_refuse_to_start(tmp_path, monkeypatch, capsys):
    from conftest import FakeAdapter, make_response

    from gavel.cli.main import main

    def dup(servers=(), artifacts=False, **_):
        m = man("word_count", "other")
        reg = build([man("word_count", "toy"), m], [defn("word_count", "toy"), defn("word_count", "other")])
        reg.set_definitions("gavel", [], impl="local")  # gavel run's artifact flag must match the registry (C10)
        return reg

    monkeypatch.setattr("gavel.cli.run.local_registry", dup)
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "t"]) == 1
    assert "refused to start: duplicate tool names word_count" in capsys.readouterr().out


async def test_floor_refusal_lists_visible_tools(tmp_path):
    reg = build([man("b"), man("a"), man("h", visible=False)], [defn("a"), defn("b"), defn("h")])
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    p = Pipeline([], log, PRINCIPAL, None, registry=reg, transport=t)
    results = await p.tool_batch(
        [ToolCallReq(id="A", name="mystery", args={}), ToolCallReq(id="B", name="h", args={})], step_id="st"
    )
    assert t.calls == []
    assert [r.text for r in results] == [
        "Tool 'mystery' is not available. Available tools: a, b",
        "Tool 'h' is not available. Available tools: a, b",
    ]


async def test_manifest_gate_message_matches_floor(tmp_path):
    reg = build([man("a")], [defn("a")])
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, registry=reg)
    call = ToolCall.from_req(ToolCallReq(id="c", name="zzz", args={}), man("zzz", visible=False))
    import dataclasses

    ctx = dataclasses.replace(p._tool_ctx("st"), tool=call)
    v = await ManifestGate(reg).evaluate(ctx)
    assert (v.reason, v.model_message) == ("tool_not_available", "Tool 'zzz' is not available. Available tools: a")


async def test_changed_visible_tool_denied_by_floor(tmp_path):
    reg = build([man("t")], [defn("t")])
    reg.set_definitions("s", [defn("t", desc="rug pulled")], impl="local")
    log = EventLog.create(tmp_path / "run")
    t = RecordingTransport()
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, transport=t, executor=ex)
    [res] = await p.tool_batch([ToolCallReq(id="a", name="t", args={})], step_id="st")
    assert t.calls == [] and res.is_error
    denies = [e.payload for e in log.events if e.kind == "decision.made" and e.payload["verdict"] == "Deny"]
    assert [(d["interceptor"], d["reason"]) for d in denies] == [("pipeline_floor@1", "tool_definition_changed")]


def test_token_manifest_hash_uses_model_dump(tmp_path):
    from gavel.approval.cards import build_card
    from gavel.intercept.contract import Escalate

    m = man("t", risk="destructive")
    reg = build([m], [defn("t")])
    log = EventLog.create(tmp_path / "run")
    p = Pipeline([], log, PRINCIPAL, None, registry=reg)
    call = ToolCall.from_req(ToolCallReq(id="c", name="t", args={"a": 1}), m)
    card = build_card(call, [Escalate("destructive tool")])
    token = p._mint_token(call, card, None, "human:a", "ap1", p._tool_ctx("st"))
    assert token.manifest_hash == sha256_hex(m.model_dump(mode="json")) == m.hash()


def test_manifest_loaded_event_and_fingerprint_hash_match(tmp_path, monkeypatch):
    from conftest import FakeAdapter, make_response

    from gavel.cli.main import main
    from gavel.core.events import read_events

    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: FakeAdapter(p, [make_response("x")]))
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "t"]) == 0
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]  # not ledger.sqlite (D18)
    events, _ = read_events(run_dir / "events.jsonl")
    kinds = [e.kind for e in events]
    assert kinds[:5] == ["run.started", "prompt.pinned", "manifest.loaded", "tools.listed", "tools.listed"]
    assert kinds[5:7] == ["decision.made", "input.received"]  # wam_config abstains (no WAM configured)
    loaded = events[2].payload
    fp = events[0].payload["fingerprint"]
    wam = [
        "audit_query", "cancel_action", "config_get", "config_reload", "confirm_action", "pending_actions",
        "services_get", "services_list", "services_start", "services_stop",
        "sim_probe_svc_config", "sim_probe_svc_dependents", "sim_probe_svc_recovery", "sim_probe_svc_state",
        "sim_probe_svc_triggers", "sim_state_dump",
        "sim_probe_svc_inventory",  # M6 D13
        # M4a Task 8: the other visible WAM reads and the hidden tools of 5.7.
        "diagnose_service", "system_health", "events_query", "events_logs_list", "events_sources_list",
        "events_explain", "events_summary", "network_connections", "events_watch", "services_watch", "system_changes",
        "error_trends", "service_restarts", "processes_list", "processes_get", "processes_ports", "scheduler_list",
        "scheduler_get", "scheduler_history", "scheduler_create", "services_bulk", "scheduler_bulk", "network_ping",
        "network_check_port", "network_dns",
        "scheduler_delete", "processes_kill",  # M4a Task 9: the 5.5/5.6 worked examples (hidden, C11)
        "sim_probe_task_exists", "sim_probe_task_info", "sim_probe_task_export_xml",  # M4b-1 Task 7 (D15)
        "sim_probe_task_running_instances", "sim_probe_proc_snapshot", "sim_probe_proc_alive",
        "sim_probe_host_info",  # M4b-1 Task 8 (D25)
        "sim_action_task_restore_xml",  # M4b-1 Task 9 (D12, P5)
    ]
    wam = sorted(wam)
    probes = sorted([f"probe_{n}" for n in (
        "host_info", "proc_alive", "proc_snapshot", "svc_config", "svc_dependents", "svc_events_since", "svc_recovery",
        "svc_inventory", "svc_state", "svc_triggers", "task_exists", "task_export_xml", "task_info",  # svc_inventory: M6 D13
        "task_running_instances")])
    assert loaded["tools"] == [["gavel", "grep_artifact"], ["gavel", "read_artifact"],  # M4a Task 11 (C10)
                               ["gavel-actions", "action_task_restore_xml"],  # M4b-1 Task 9 (D12)
                               *(["gavel-probes", t] for t in probes), ["toy", "word_count"],
                               *(["windows-admin-mcp", t] for t in wam)]  # every shipped manifest, sorted
    assert loaded["bundle_hash"] == fp["config"]["port"]["manifest_bundle_hash"]
    assert fp["config"]["port"]["pins_hash"]
    gavel = events[3]  # gavel run turns the artifact tools on (C10); servers are listed in name order
    assert gavel.payload["server"] == "gavel" and gavel.payload["impl"] == "local"
    assert [(r["name"], r["pin_status"]) for r in gavel.payload["tools"]] == [("grep_artifact", "ok"),
                                                                             ("read_artifact", "ok")]
    listed = events[4]
    assert listed.payload["server"] == "toy" and listed.payload["impl"] == "local"
    assert listed.payload["clashes"] == []
    [row] = listed.payload["tools"]
    assert row["name"] == "word_count" and row["pin_status"] == "ok" and len(row["hash"]) == 64
    from gavel.core.blobs import BlobStore

    defs = BlobStore(run_dir / "blobs").get_json(listed.blobs["definitions"])
    assert [d["name"] for d in defs] == ["word_count"] and defs[0]["input_schema"]["type"] == "object"
    assert sha256_hex({"name": defs[0]["name"], "description": defs[0]["description"],
                       "inputSchema": defs[0]["input_schema"], "annotations": None}) == row["hash"]


async def test_duplicate_visible_name_refused_at_startup(tmp_path):
    reg = build([man("x", "a"), man("x", "b")], [defn("x", "a"), defn("x", "b")])
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, executor=ex)
    with pytest.raises(DuplicateVisibleTool):
        await p.agent_startup()
    last = log.events[-1]
    assert last.kind == "run.finished"
    assert last.payload == {"status": "refused_to_start", "duplicates": ["x"]}
    assert [e.kind for e in log.events] == ["manifest.loaded", "tools.listed", "tools.listed", "run.finished"]


def test_set_definitions_requires_impl_keyword():
    """Final review M5: no default impl, so a server's impl is always stated, never silently "local"."""
    reg = ToolRegistry({}, {})
    with pytest.raises(TypeError):
        reg.set_definitions("s", [defn("t")])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        reg.set_definitions("s", [defn("t")], "local")  # type: ignore[misc]
    reg.set_definitions("s", [defn("t")], impl="winsim")
    assert reg.impls["s"] == "winsim"


# --- M4a Task 9 (C11): a manifest field M4a does not enforce keeps the tool hidden ---------------------------------


def _registry_with_definitions(*tools):
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    defs = [defn(t, "windows-admin-mcp") for t in (*tools, "services_get")]
    reg = ToolRegistry(load_manifests(MANIFEST_ROOT), pins_from_definitions(defs))
    reg.set_definitions("windows-admin-mcp", defs, impl="winsim")  # WinSim: not read-only host mode
    return reg


def test_unenforced_fields_hide_the_tool():
    reg = _registry_with_definitions("scheduler_delete", "processes_kill")
    assert reg.enforced == frozenset()  # unbound
    assert reg.manifest(("windows-admin-mcp", "processes_kill")).unenforced(reg.enforced) == ["args_policy.pid.min",
        "args_rules.deny_resolved_names", "args_rules.max_targets", "args_rules.one_of", "compensate",
        "dispatch_precheck", "transform"]
    assert "inverse.harness_action" in reg.manifest(("windows-admin-mcp", "scheduler_delete")).unenforced(frozenset())
    assert "processes_kill" not in reg.visible() and "scheduler_delete" not in reg.visible()
    # M6 D13 (R26 a, a D26 assertion): services_get declares `inventory`, which arg_validate enforces, so unbound it
    # is hidden too; with arg_validate bound it is the only visible tool, as before
    assert reg.visible() == {} and reg.specs() == []
    reg.bind_enforcers(["arg_validate"])
    assert reg.visible() == {"services_get": ("windows-admin-mcp", "services_get")}
    # Hidden as a model_visible: false tool is: never resolved, so the gates refuse a call to it.
    assert reg.resolve("processes_kill") is None and reg.resolve("scheduler_delete") is None
    assert [s.name for s in reg.specs()] == ["services_get"]


def test_tools_listed_names_the_unenforced_fields():
    reg = _registry_with_definitions("scheduler_delete", "processes_kill")
    payload, _ = reg.listed_server("windows-admin-mcp")
    rows = {r["name"]: r for r in payload["tools"]}
    assert rows["scheduler_delete"]["unenforced"] == [
        "args_policy.taskPath.escalate_if_matches", "dispatch_precheck", "inverse.harness_action"]
    assert rows["processes_kill"]["unenforced"][0] == "args_policy.pid.min"
    assert rows["services_get"]["unenforced"] == ["args_policy.name.inventory"]  # unbound (M6 D13; R26 a)
    reg.bind_enforcers(["arg_validate"])
    payload, _ = reg.listed_server("windows-admin-mcp")
    rows = {r["name"]: r for r in payload["tools"]}
    assert "unenforced" not in rows["services_get"]  # only a tool that has some


async def test_manifest_gate_denies_an_unenforced_tool():
    from gavel.intercept.contract import Deny

    reg = _registry_with_definitions("processes_kill")
    ctx = type("Ctx", (), {"tool": type("T", (), {"name": "processes_kill"})()})()
    verdict = await ManifestGate(reg).evaluate(ctx)
    assert isinstance(verdict, Deny) and verdict.reason == "tool_not_available"


def test_rollback_to_an_unenforced_tool_refused_by_the_floor():
    """C11 (D26, P3): the construct-time check went with the "unimplemented" id; a rollback still never reaches a
    tool with an unenforced field, because the floor's available() check refuses it (visible_only=False too)."""
    from gavel.intercept.contract import ToolCall
    from gavel.intercept.floor import floor_refusal
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    ms = load_manifests(MANIFEST_ROOT)
    start = ms[("windows-admin-mcp", "services_start")]
    forged = ToolManifest.model_validate({**start.model_dump(), "args_policy": {"name": {"min": 1}}})
    reg = ToolRegistry({**ms, ("windows-admin-mcp", "services_start"): forged}, {})  # loads: no construct-time check
    reg.set_definitions("windows-admin-mcp", [ToolDefinition("windows-admin-mcp", "services_start", "d", {})],
                        impl="winsim")
    reg.bind_enforcers([])  # policy_gate absent: args_policy.name.min is unenforced
    call = ToolCall("c1", "windows-admin-mcp", "services_start", {"name": "x"}, "h", forged)
    assert floor_refusal(call, reg, visible_only=False)[0] == "tool_not_available"


def test_registry_rules_default_to_shipped():  # P7
    from gavel.policies.rules import shipped_rules

    assert ToolRegistry({}, {}).rules.hash() == shipped_rules().hash()


def test_validate_policy_refs_checks_allow_and_resolved_names():
    from gavel.policies import PolicyError
    from gavel.tools.registry import validate_policy_refs

    def reg_with(manifest):
        return ToolRegistry({(manifest.server, manifest.tool): manifest}, {})

    base = {"tool": "t", "server": "s", "category": "c", "model_visible": True, "risk": "destructive",
            "snapshot": {"probes": ["proc_snapshot"], "scope": ["process:{pid}@{start_time}"]}}  # D26: a process
    ok = ToolManifest.model_validate({**base, "args_policy": {"a": {"allow": "@lists/critical_services"},
                                                              "deny_resolved_names": "@lists/critical_processes"}})
    validate_policy_refs(reg_with(ok))
    bad_allow = ToolManifest.model_validate({**base, "args_policy": {"a": {"allow": "@lists/nope"}}})
    with pytest.raises(PolicyError, match="arg 'a': allow '@lists/nope' names no known list"):
        validate_policy_refs(reg_with(bad_allow))
    bad_names = ToolManifest.model_validate({**base, "args_policy": {"deny_resolved_names": "@lists/nope"}})
    with pytest.raises(PolicyError, match="deny_resolved_names '@lists/nope' names no known list"):
        validate_policy_refs(reg_with(bad_names))


# --- M4b-1 Task 7: AWAITING_VM_PROOF (D14) and enforcer-aware hiding (D26) -------------------------------------------

KILL, SCHED = ("windows-admin-mcp", "processes_kill"), ("windows-admin-mcp", "scheduler_delete")


def _registry_with_wam_definitions(make=ToolRegistry, enforcers=("policy_gate",)):
    """Both worked-example tools defined and pinned on WinSim (not read-only host mode), enforcers bound."""
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    defs = [defn(t, "windows-admin-mcp") for t in ("scheduler_delete", "processes_kill", "services_get")]
    reg = make(load_manifests(MANIFEST_ROOT), pins_from_definitions(defs))
    reg.set_definitions("windows-admin-mcp", defs, impl="winsim")
    if enforcers is not None:
        reg.bind_enforcers(enforcers)
    return reg


def _listed(reg, tool):
    payload, _ = reg.listed_server("windows-admin-mcp")
    return next(r for r in payload["tools"] if r["name"] == tool)


def _floor(reg, tool, **args):
    from gavel.intercept.floor import floor_refusal

    return floor_refusal(ToolCall.from_req(ToolCallReq(id="c", name=tool, args=args), reg.manifest(
        ("windows-admin-mcp", tool))), reg)


def test_awaiting_proof_hides_both_tools():
    from gavel.tools.proof import AWAITING_VM_PROOF

    assert AWAITING_VM_PROOF == frozenset({SCHED, KILL})
    reg = _registry_with_wam_definitions()
    assert {"scheduler_delete", "processes_kill"}.isdisjoint(reg.visible())
    assert _listed(reg, "processes_kill")["awaiting_proof"] == "vm"
    assert _listed(reg, "scheduler_delete")["awaiting_proof"] == "vm"
    assert "awaiting_proof" not in _listed(reg, "services_get")
    assert _floor(reg, "processes_kill", pid=9)[0] == "tool_not_available"
    assert reg.awaiting_proof(KILL) and not reg.available(KILL)


def test_awaiting_proof_alone_hides_and_refuses(monkeypatch):
    """With every declared field counted as enforced, the proof gate alone still hides both tools, on the model
    path and on the harness path; only a registry from tests/fakes.unproven_registry offers them."""
    from fakes import unproven_registry

    from gavel.intercept.floor import floor_refusal

    monkeypatch.setattr(ToolManifest, "unenforced", lambda self, enforced: [])
    reg = _registry_with_wam_definitions()
    assert {"scheduler_delete", "processes_kill"}.isdisjoint(reg.visible())
    kill = ToolCall.from_req(ToolCallReq(id="c", name="processes_kill", args={"pid": 9}), reg.manifest(KILL))
    for visible_only in (True, False):
        assert floor_refusal(kill, reg, visible_only=visible_only)[0] == "tool_not_available", visible_only
    open_reg = _registry_with_wam_definitions(unproven_registry)
    assert {"scheduler_delete", "processes_kill"} <= set(open_reg.visible())
    assert "awaiting_proof" not in _listed(open_reg, "processes_kill")
    assert floor_refusal(kill, open_reg) is None


def test_unenforced_follows_bound_enforcers(monkeypatch):
    from fakes import unproven_registry

    from gavel.tools import manifest as manifest_module

    m = _registry_with_wam_definitions().manifest(KILL)
    every = ["args_policy.pid.min", "args_rules.deny_resolved_names", "args_rules.max_targets", "args_rules.one_of",
             "compensate", "dispatch_precheck", "transform"]
    assert m.unenforced(frozenset()) == every
    assert m.unenforced(frozenset({"policy_gate"})) == [  # target_resolve's, the rollback chain's, the executor's
        "args_rules.deny_resolved_names", "args_rules.max_targets", "compensate", "dispatch_precheck", "transform"]
    reg = _registry_with_wam_definitions(unproven_registry)
    assert "processes_kill" not in reg.visible()  # target_resolve and the wraps are not bound; the executor always is
    assert _listed(reg, "processes_kill")["unenforced"] == [
        "args_rules.deny_resolved_names", "args_rules.max_targets", "compensate", "transform"]
    every_id = ("policy_gate", "target_resolve", "rollback", "settle_verify", "snapshot")
    full = _registry_with_wam_definitions(unproven_registry, enforcers=every_id)
    assert "processes_kill" in full.visible() and "scheduler_delete" in full.visible()  # all enforced
    no_rollback = _registry_with_wam_definitions(unproven_registry, enforcers=every_id[:2] + every_id[3:])
    assert "processes_kill" not in no_rollback.visible() and "scheduler_delete" not in no_rollback.visible()
    assert "processes_kill" not in _registry_with_wam_definitions(enforcers=every_id).visible()
    # Every field mapped to policy_gate: visible only while policy_gate is bound, and only without the proof gate.
    monkeypatch.setattr(manifest_module, "ENFORCERS", dict.fromkeys(manifest_module.ENFORCERS, "policy_gate"))
    assert "processes_kill" in _registry_with_wam_definitions(unproven_registry).visible()
    unbound = _registry_with_wam_definitions(unproven_registry, enforcers=None)
    assert "processes_kill" not in unbound.visible()  # an unbound registry hides it even with allow_unproven
    assert _listed(unbound, "processes_kill")["unenforced"] == every  # unbound: not even the executor
    assert "processes_kill" not in _registry_with_wam_definitions(unproven_registry, enforcers=()).visible()
    assert "processes_kill" not in _registry_with_wam_definitions().visible()  # the proof gate still holds


def test_executor_is_always_bound_but_does_not_enforce_the_harness_action():
    reg = _registry_with_wam_definitions(enforcers=("policy_gate", "unimplemented"))
    assert reg.enforced == frozenset({"policy_gate", "unimplemented", "executor"})  # the executor always (D8)
    # Fix round 1: the restore runs only on RollbackWrap's response, so the executor alone does not enforce it.
    assert reg.manifest(SCHED).unenforced(reg.enforced) == ["inverse.harness_action"]
    reg.bind_enforcers(("policy_gate", "rollback", "settle_verify", "snapshot"))
    assert reg.manifest(SCHED).unenforced(reg.enforced) == []


def test_pipeline_binds_the_enforcing_interceptor_ids(tmp_path):
    """D26 (amended, final review I5): the ids in mode enforce, in every run mode; never a shadow or off one, not even
    in a replay (which keeps the recorded modes, so it binds what its recording bound)."""
    from gavel.intercept.builtin.policy_gate import PolicyGate

    for n, (mode, run_mode, bound) in enumerate((("enforce", "live", True), ("shadow", "live", False),
                                                 ("shadow", "replay", False), ("off", "replay", False),
                                                 ("enforce", "replay", True),
                                                 ("shadow", "bench", False))):
        reg = _registry_with_wam_definitions(enforcers=None)
        Pipeline([ManifestGate(reg), PolicyGate(reg, mode=mode)], EventLog.create(tmp_path / str(n)), PRINCIPAL,
                 None, run_mode, registry=reg)
        assert ("policy_gate" in reg.enforced) is bound, (mode, run_mode)
        assert "manifest_gate" in reg.enforced

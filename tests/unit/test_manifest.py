import json
import re
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from gavel.core.canon import sha256_hex
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import (
    ManifestError,
    ServerPin,
    ToolManifest,
    load_manifests,
    on_outcome_disagreements,
)
from gavel.tools.servers import PROBES_SERVER_NAME

BASE = {"tool": "t", "server": "s", "category": "c", "model_visible": True, "risk": "read"}
# A process target with a mutating risk: where TargetResolve and the precheck run (Task 8 review, D26).
PROC = {**BASE, "risk": "destructive", "snapshot": {"probes": ["proc_snapshot"], "scope": ["process:{pid}@{start_time}"]}}


def write(root, server_dir, tool, body, fname=None):
    d = root / server_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{fname or tool}.yaml").write_text(body, encoding="utf-8")


def yaml_of(**over):
    return "\n".join(f"{k}: {json.dumps(v)}" for k, v in {**BASE, **over}.items()) + "\n"


def test_manifest_rejects_unknown_field():
    with pytest.raises(ValidationError):
        ToolManifest(**BASE, surprise=1)
    with pytest.raises(ValidationError):
        ToolManifest(**{**BASE, "risk": "spicy"})
    with pytest.raises(ValidationError):  # category is required
        ToolManifest(**{k: v for k, v in BASE.items() if k != "category"})


def test_manifest_is_frozen_with_defaults():
    m = ToolManifest(**BASE, server_pin={"package": "p", "commit": "abc"})
    assert m.server_pin == ServerPin(package="p", commit="abc")
    assert m.native_gate == "none" and m.args_policy == {} and m.reversibility is None
    with pytest.raises(ValidationError):
        m.risk = "write"


def test_manifest_hash_is_sha_of_model_dump():
    m = ToolManifest(**BASE)
    assert m.hash() == sha256_hex(m.model_dump(mode="json"))
    assert m.hash() != ToolManifest(**{**BASE, "risk": "write"}).hash()


def test_load_manifests_keys_by_server_and_tool(tmp_path):
    write(tmp_path, "srv-a", "t", yaml_of(server="a"))
    write(tmp_path, "srv-b", "t", yaml_of(server="b"))
    write(tmp_path, "srv-b", "u", yaml_of(server="b", tool="u", risk="destructive", reversibility="inverse_op"))
    got = load_manifests(tmp_path)
    assert sorted(got) == [("a", "t"), ("b", "t"), ("b", "u")]
    assert got[("b", "u")].reversibility == "inverse_op"


def test_load_manifests_duplicate_key_raises(tmp_path):
    write(tmp_path, "one", "t", yaml_of())
    write(tmp_path, "two", "t", yaml_of())
    with pytest.raises(ManifestError, match="duplicate"):
        load_manifests(tmp_path)


def test_load_manifests_tool_must_match_file_stem(tmp_path):
    write(tmp_path, "one", "t", yaml_of(tool="other"), fname="t")
    with pytest.raises(ManifestError, match="stem"):
        load_manifests(tmp_path)


def test_load_manifests_bad_file_names_the_path(tmp_path):
    write(tmp_path, "one", "t", yaml_of(surprise=1))
    with pytest.raises(ManifestError, match=r"t\.yaml"):
        load_manifests(tmp_path)


def test_shipped_toy_manifest_loads():
    got = load_manifests(MANIFEST_ROOT)
    m = got[("toy", "word_count")]
    assert (m.risk, m.model_visible, m.category) == ("read", True, "text")


def test_manifest_yaml_is_strict_about_types(tmp_path):
    for bad in ('model_visible: "false"', "model_visible: 0", "model_visible: yes_please"):
        write(tmp_path, "one", "t", yaml_of().replace("model_visible: true", bad))
        with pytest.raises(ManifestError):
            load_manifests(tmp_path)
    write(tmp_path, "one", "t", yaml_of() + "server_pin:\n  package: p\n  commit: c\n")
    assert load_manifests(tmp_path)[("s", "t")].server_pin == ServerPin(package="p", commit="c")
    with pytest.raises(ValidationError):
        ToolManifest(**{**BASE, "model_visible": "false"})


def test_manifest_yaml_duplicate_mapping_key_rejected(tmp_path):
    write(tmp_path, "one", "t", yaml_of() + "risk: destructive\n")
    with pytest.raises(ManifestError, match=r"t\.yaml.*risk"):
        load_manifests(tmp_path)


def test_manifest_yaml_unhashable_key_is_manifest_error(tmp_path):
    """A complex (unhashable) mapping key is a ManifestError naming the file, never a bare TypeError."""
    write(tmp_path, "one", "t", yaml_of() + "? [a, b]\n: 1\n")
    with pytest.raises(ManifestError, match=r"t\.yaml"):
        load_manifests(tmp_path)


# --- Task 7: typed design 5.4 fields and the harness_read field ------------------------------------------


def test_manifest_typed_safe_change_fields():
    from gavel.tools.manifest import ArgPolicy, Effect, OnOutcome, ProbePlan, Settle

    ms = load_manifests(MANIFEST_ROOT)
    stop = ms[("windows-admin-mcp", "services_stop")]
    assert isinstance(stop.settle, Settle) and stop.settle.deadline_s == 60 and stop.settle.stability == "derived"
    assert isinstance(stop.on_outcome, OnOutcome) and stop.on_outcome.mismatch == "rollback_then_escalate"
    assert isinstance(stop.args_policy["name"], ArgPolicy) and stop.args_policy["name"].no_wildcards is True
    assert stop.args_policy["name"].deny == "@lists/critical_services"
    assert stop.args_policy["force"].escalate_if_true == "stops dependents" and stop.args_policy["force"].default is False
    assert isinstance(stop.preview, ProbePlan) and stop.preview.probes == ["svc_state", "svc_config", "svc_dependents"]
    assert stop.preview.render == (  # D17: plain {placeholder} fields only
        "Stop service {name} ({display_name}). Status now: {status}. Start mode: {start_mode}.\n"
        "Running dependents: {running_dependents}.\n"
        "{force_note}\n"
    )
    assert stop.settle.poll.backoff == 1.5 and stop.settle.poll.max_ms == 2000
    assert all(isinstance(e, Effect) for e in [*stop.expected_effect, *stop.invariants])
    assert stop.expected_effect[1].when == "force" and stop.invariants[1].when == "not force"
    assert stop.verifier.probes == ["svc_state", "svc_dependents"]
    assert stop.inverse[1].for_each == "d in snapshot.dependents if d.status == Running"
    assert stop.recovery_tools == ["services_get", "services_start", "gavel.rollback", "escalate"]
    start = ms[("windows-admin-mcp", "services_start")]
    assert start.snapshot.probes == ["svc_state", "svc_config", "svc_dependents"]
    assert start.snapshot.scope == ["service:{name}", "service:{d} for d in depends_on"]
    assert [(e.resource, e.field, e.equals) for e in start.expected_effect] == [
        ("service:{name}", "status", "Running"), ("service:{d} for d in depends_on", "status", "Running"),
    ]
    assert [(e.resource, e.field, e.unchanged) for e in start.invariants] == [("service:{name}", "start_mode", True)]
    assert start.verifier.probes == ["svc_state", "svc_dependents"]
    assert start.recovery_tools == ["services_get", "services_stop", "gavel.rollback", "escalate"]
    assert (start.on_outcome.verified, start.on_outcome.mismatch, start.on_outcome.unknown) == (
        "allow", "rollback_then_receipt", "ledger_receipt",
    )
    cfg = ms[("windows-admin-mcp", "config_get")]
    assert cfg.harness_read is not None and (cfg.harness_read.at, cfg.harness_read.args) == ("startup", {})
    other_reads = [k for k, m in ms.items() if m.harness_read is not None and k[0] != PROBES_SERVER_NAME]
    assert [k for k in other_reads if not k[1].startswith("sim_")] == [("windows-admin-mcp", "config_get")]
    dump = ms[("windows-admin-mcp", "sim_state_dump")]
    assert dump.harness_read is not None and (dump.harness_read.at, dump.harness_read.args) == ("shutdown", {})


def test_typed_fields_reject_unknown_keys_and_bad_values():
    bad = [
        {"args_policy": {"name": {"no_wildcard": True}}},  # misspelt key
        {"args_policy": {"name": {"no_wildcards": "yes"}}},
        {"args_policy": {"name": {"deny": "critical_services"}}},  # not @lists/<name>
        {"args_policy": {"name": {"deny": "@lists/"}}},
        {"preview": {"probes": ["svc_events_since"]}},  # not a probe M3b has
        {"settle": {"consistency": "eventual", "poll": {"initial_ms": 500}, "deadline_s": 60, "pending": [],
                    "terminal": [], "stability": "sometimes"}},
        {"on_outcome": {"verified": "allow", "mismatch": "shrug", "unknown": "receipt"}},
        {"inverse": [{"tool": "t", "args": {"name": 5}}]},
        {"recovery_tools": "services_get"},
    ]
    for over in bad:
        with pytest.raises(ValidationError):
            ToolManifest(**BASE, **over)


def test_deny_not_a_list_ref_is_manifest_error(tmp_path):
    write(tmp_path, "one", "t", yaml_of(args_policy={"name": {"deny": "lsass"}}))
    with pytest.raises(ManifestError, match=r"t\.yaml"):
        load_manifests(tmp_path)


def test_effect_requires_exactly_one_comparator():
    from gavel.tools.manifest import Effect

    base = {"resource": "service:{name}", "field": "status"}
    assert Effect(**base, equals="Stopped").equals == "Stopped"
    assert Effect(**base, unchanged=True).unchanged is True
    assert Effect(**base, absent=True).absent is True
    assert Effect(**base, equals=False).equals is False  # a falsy comparator is still one
    for kw in ({}, {"equals": "Stopped", "unchanged": True}, {"unchanged": True, "absent": True},
               {"equals": 1, "unchanged": False, "absent": True}):
        with pytest.raises(ValidationError):
            Effect(**base, **kw)
    with pytest.raises(ValidationError):
        Effect(**base, equals="Stopped", when="sometimes")


def test_harness_read_manifest_must_be_hidden_read():
    hidden = {**BASE, "model_visible": False}
    m = ToolManifest(**hidden, harness_read={"at": "probe", "args": {"name": "^[A-Za-z]+$"}})
    assert (m.harness_read.at, m.harness_read.args) == ("probe", {"name": "^[A-Za-z]+$"})
    assert ToolManifest(**hidden, harness_read={"at": "startup"}).harness_read.args == {}
    for over in ({"model_visible": True}, {"risk": "write"}, {"risk": "destructive"}):
        with pytest.raises(ValidationError):
            ToolManifest(**{**hidden, **over}, harness_read={"at": "startup"})
    for hr in ({"at": "sometime"}, {"at": "probe", "args": {"name": 5}}, {"at": "probe", "args": {"name": "("}},
               {"at": "probe", "extra": 1}):
        with pytest.raises(ValidationError):
            ToolManifest(**hidden, harness_read=hr)


# --- final review M2: on_outcome must agree with the 6.7 table the code applies -----------------------------------

WRITE_REV = {**BASE, "risk": "write", "reversibility": "inverse_op"}


def _oc(mismatch, unknown):
    return {"verified": "allow", "mismatch": mismatch, "unknown": unknown}


def test_on_outcome_agreeing_with_the_table_loads():
    for over, oc in (
        (WRITE_REV, _oc("rollback_then_receipt", "ledger_receipt")),
        ({**WRITE_REV, "risk": "destructive"}, _oc("rollback_then_escalate", "ledger_escalate")),
        ({**WRITE_REV, "reversibility": "irreversible"}, _oc("escalate", "ledger_escalate")),
        ({**WRITE_REV, "reversibility": None}, _oc("escalate", "ledger_escalate")),
        (BASE, _oc("receipt", "receipt")),
    ):
        assert ToolManifest(**over, on_outcome=oc).on_outcome.unknown == oc["unknown"]


def test_on_outcome_disagreeing_with_the_table_is_a_load_error(tmp_path):
    for over, oc in (
        (WRITE_REV, _oc("rollback_then_receipt", "receipt")),  # the code applies ledger_receipt
        (WRITE_REV, _oc("rollback_then_escalate", "ledger_receipt")),  # the code rolls back, then receipts
        ({**WRITE_REV, "risk": "destructive"}, _oc("rollback_then_escalate", "escalate")),
        ({**WRITE_REV, "reversibility": "irreversible"}, _oc("rollback_then_receipt", "ledger_receipt")),
        (BASE, _oc("escalate", "receipt")),
    ):
        with pytest.raises(ValidationError, match="on_outcome"):
            ToolManifest(**over, on_outcome=oc)
    write(tmp_path, "one", "t", yaml_of(risk="write", reversibility="inverse_op",
                                        on_outcome=_oc("rollback_then_receipt", "receipt")))
    with pytest.raises(ManifestError, match=r"(?s)t\.yaml.*on_outcome"):
        load_manifests(tmp_path)


def test_shipped_on_outcome_agrees_with_code():
    ms = load_manifests(MANIFEST_ROOT)
    assert ms[("windows-admin-mcp", "services_start")].on_outcome.unknown == "ledger_receipt"
    assert ms[("windows-admin-mcp", "services_stop")].on_outcome.unknown == "ledger_escalate"


SPEC = Path(__file__).resolve().parents[2] / "docs" / "design" / "gavel-design.md"


def _spec_yaml_blocks_with(key):
    text = SPEC.read_text(encoding="utf-8")
    blocks = re.findall(r"^```yaml\n(.*?)^```", text, flags=re.DOTALL | re.MULTILINE)
    return [yaml.safe_load(b) for b in blocks if re.search(rf"^{key}:", b, flags=re.MULTILINE)]


def test_spec_worked_examples_agree_with_the_table():
    blocks = _spec_yaml_blocks_with("on_outcome")
    assert len(blocks) == 3
    for b in blocks:
        assert on_outcome_disagreements(b["risk"], b.get("reversibility"), b["on_outcome"]) == [], b


def test_on_outcome_disagreements_names_each_key():
    ok = {"verified": "allow", "mismatch": "rollback_then_escalate", "unknown": "ledger_escalate"}
    assert on_outcome_disagreements("destructive", "inverse_op", ok) == []
    bad = on_outcome_disagreements("destructive", "compensate", ok)
    assert len(bad) == 1 and "mismatch" in bad[0]


# --- M4a Task 9: the worked-example manifests (design 5.5, 5.6) and the C11 fields ------------------------------

WAM = "windows-admin-mcp"


def _spec_block(tool):
    """The YAML block of design 5.5 (scheduler_delete) or 5.6 (processes_kill)."""
    [block] = [b for b in _spec_yaml_blocks_with("tool") if b["tool"] == tool]
    return ToolManifest.model_validate(block)


def _shipped(tool):
    return load_manifests(MANIFEST_ROOT)[(WAM, tool)]


def _norm(m, field):
    return m.model_dump(mode="json")[field]


def test_worked_examples_match_spec_blocks():
    for tool in ("scheduler_delete", "processes_kill"):
        spec, shipped = _spec_block(tool), _shipped(tool)
        for f in ("risk", "reversibility", "idempotent", "retry_safe", "native_gate", "expected_effect", "verifier",
                  "settle", "on_outcome", "dispatch_precheck", "inverse"):
            assert _norm(shipped, f) == _norm(spec, f), (tool, f)
        # The whole block, verbatim: only server_pin (C8) is added.
        assert shipped.server_pin == ServerPin(package="windows-admin-mcp@1.1.0", commit="13afa1b")
        assert shipped.model_copy(update={"server_pin": None}) == spec, tool


def test_worked_example_fields_are_typed():
    sd, pk = _shipped("scheduler_delete"), _shipped("processes_kill")
    assert sd.dispatch_precheck.probes == ["task_running_instances"]
    assert sd.dispatch_precheck.require == {"running_instances": 0}
    assert sd.args_policy["taskPath"].escalate_if_matches == r"^\\Microsoft\\Windows\\"
    [step] = sd.inverse
    assert (step.tool, step.harness_action) == (None, "task_restore_xml")
    assert step.args == {"xml": "@snapshot.task_export_xml", "path": "{taskPath}", "name": "{taskName}"}
    assert step.caveat.startswith("stored credentials are lost")
    assert pk.inverse is None and pk.compensate.offer_to_human == "relaunch {path} {cmdline}"
    assert pk.transform.name_to_pids is True and pk.args_policy["pid"].min == 5
    assert pk.dispatch_precheck.probes == ["proc_alive"] and pk.dispatch_precheck.require == {}
    assert (pk.args_rules.one_of, pk.args_rules.deny_resolved_names, pk.args_rules.max_targets) == (
        ["pid", "name"], "@lists/critical_processes", 5)


def test_args_rules_lifted_out_of_args_policy():
    pk = _shipped("processes_kill")
    assert set(pk.args_policy) == {"pid", "name", "force"}  # argument names only
    m = ToolManifest(**PROC, args_policy={"pid": {"type": "integer"}, "one_of": ["pid", "name"], "max_targets": 3,
                                          "deny_resolved_names": "@lists/x"})
    assert set(m.args_policy) == {"pid"}
    assert (m.args_rules.one_of, m.args_rules.max_targets, m.args_rules.deny_resolved_names) == (
        ["pid", "name"], 3, "@lists/x")
    assert ToolManifest(**BASE, args_policy={"pid": {}}).args_rules is None
    again = ToolManifest.model_validate(m.model_dump())  # a dump round-trips
    assert again == m
    for bad in ({"args_policy": {"one_of": ["a"]}, "args_rules": {"max_targets": 1}},  # declared twice
                {"args_policy": {"deny_resolved_names": "critical_processes"}},  # not @lists/<name>
                {"args_policy": {"max_targets": "5"}}, {"args_policy": {"one_of": "pid"}},
                {"args_rules": {"surprise": 1}}):
        with pytest.raises(ValidationError):
            ToolManifest(**BASE, **bad)


def test_inverse_step_needs_exactly_one_of_tool_or_harness_action():
    from gavel.tools.manifest import InverseStep

    assert InverseStep(tool="services_start", args={}).harness_action is None
    assert InverseStep(harness_action="task_restore_xml", args={}, caveat="c").tool is None
    for kw in ({}, {"tool": "t", "harness_action": "a"}):
        with pytest.raises(ValidationError, match="exactly one of tool or harness_action"):
            InverseStep(args={}, **kw)


def test_verifier_requires_settle():
    over = {**BASE, "risk": "destructive", "snapshot": {"probes": ["svc_state"]}, "verifier": {"probes": ["svc_state"]}}
    with pytest.raises(ValidationError, match="t: verifier needs settle"):
        ToolManifest(**over)
    settle = {"consistency": "strong", "poll": {"initial_ms": 200}, "deadline_s": 5, "pending": [], "terminal": []}
    assert ToolManifest(**over, settle=settle).verifier is not None
    with pytest.raises(ValidationError, match="r: verifier needs settle"):  # a read too: nothing to poll with
        ToolManifest(**{**BASE, "tool": "r", "verifier": {"probes": ["svc_state"]}})


def test_unenforced_names_each_field_present():
    none = frozenset()  # nothing bound: every declared C11 field is unenforced (D26)
    assert ToolManifest(**BASE).unenforced(none) == []
    inv = ["args_policy.name.inventory"]  # M6 D13: arg_validate's field (R26 c)
    assert _shipped("services_stop").unenforced(none) == inv and _shipped("services_start").unenforced(none) == inv
    assert _shipped("services_stop").unenforced(frozenset({"arg_validate"})) == []
    assert _shipped("processes_kill").unenforced(none) == [
        "args_policy.pid.min", "args_rules.deny_resolved_names", "args_rules.max_targets", "args_rules.one_of",
        "compensate", "dispatch_precheck", "transform"]
    assert _shipped("scheduler_delete").unenforced(none) == [
        "args_policy.taskPath.escalate_if_matches", "dispatch_precheck", "inverse.harness_action"]
    m = ToolManifest(**PROC, args_policy={"n": {"min": 0}}, transform={})  # present, even at a falsy value
    assert m.unenforced(none) == ["args_policy.n.min", "transform"]
    shipped = [m for m in load_manifests(MANIFEST_ROOT).values() if m.unenforced(frozenset({"arg_validate"}))]
    assert sorted(m.tool for m in shipped) == ["processes_kill", "scheduler_delete"]
    declares = sorted(m.tool for m in load_manifests(MANIFEST_ROOT).values() if m.unenforced(none) == inv)
    assert declares == ["diagnose_service", "services_get", "services_start", "services_stop"]


def test_empty_enforcer_tuple_is_refused(monkeypatch):
    """Fix round 2: an empty tuple would make `frozenset() <= enforced` true, a field enforced by nothing."""
    from gavel.tools import manifest
    from gavel.tools.manifest import ENFORCERS, check_enforcers, enforcer_ids

    check_enforcers(ENFORCERS)  # the shipped table passes (it also ran at import)
    assert enforcer_ids("policy_gate") == {"policy_gate"} and enforcer_ids(("a", "b")) == {"a", "b"}
    for bad in ((), ("",), ""):
        with pytest.raises(ValueError, match="at least one interceptor id"):
            enforcer_ids(bad)
    with pytest.raises(ValueError):
        check_enforcers({**ENFORCERS, "compensate": ()})
    monkeypatch.setattr(manifest, "ENFORCERS", {**ENFORCERS, "inverse.harness_action": ()})
    with pytest.raises(ValueError):  # and at use: an empty value never reads as enforced
        _shipped("scheduler_delete").unenforced(frozenset())


def test_unenforced_follows_the_enforcer_table():
    """D26: a field is unenforced unless its enforcer id is bound. Task 8 landed target_resolve and the executor's
    fields; Task 9 the harness-action inverse (the rollback chain, fix round 1), and the "unimplemented" staging id is gone."""
    from gavel.tools import manifest
    from gavel.tools.manifest import ENFORCERS, EXECUTOR

    assert ENFORCERS == {
        "args_policy.min": "policy_gate", "args_policy.max": "policy_gate", "args_policy.enum": "policy_gate",
        "args_policy.allow": "policy_gate", "args_policy.escalate_if_matches": "policy_gate",
        "args_rules.one_of": "policy_gate", "args_rules.deny_resolved_names": "target_resolve",
        "args_rules.max_targets": "target_resolve", "transform": "target_resolve", "dispatch_precheck": EXECUTOR,
        "compensate": ("rollback", "settle_verify", "snapshot"), "inverse.harness_action": ("rollback", "settle_verify", "snapshot"),
        "args_policy.inventory": "arg_validate",  # M6 D13 (R26 c)
    }
    assert not hasattr(manifest, "UNIMPLEMENTED") and not hasattr(ToolManifest, "unimplemented")
    m = ToolManifest(**BASE, args_policy={"n": {"type": "integer", "min": 0, "max": 9, "enum": [1]},
                                          "s": {"allow": "@lists/critical_services", "escalate_if_matches": "x"}})
    assert m.unenforced(frozenset()) == ["args_policy.n.enum", "args_policy.n.max", "args_policy.n.min",
                                         "args_policy.s.allow", "args_policy.s.escalate_if_matches"]
    assert m.unenforced(frozenset({"policy_gate"})) == []
    sched = _shipped("scheduler_delete")
    assert sched.unenforced(frozenset({"policy_gate"})) == ["dispatch_precheck", "inverse.harness_action"]
    assert sched.unenforced(frozenset({"policy_gate", EXECUTOR})) == ["inverse.harness_action"]  # not the executor
    assert sched.unenforced(frozenset({"policy_gate", EXECUTOR, "rollback", "settle_verify"})) == [
        "inverse.harness_action"]  # every id of a tuple must enforce
    assert sched.unenforced(frozenset({"policy_gate", EXECUTOR, "rollback", "settle_verify", "snapshot"})) == []
    with pytest.raises(TypeError):
        sched.unenforced()  # no default: a caller must say what enforces


def test_escalate_if_matches_must_compile():
    with pytest.raises(ValidationError):
        ToolManifest(**BASE, args_policy={"n": {"escalate_if_matches": "("}})


def test_shipped_manifests_still_load_and_agree_with_6_7():
    ms = load_manifests(MANIFEST_ROOT)
    for tool in ("scheduler_delete", "processes_kill"):
        m = ms[(WAM, tool)]
        assert on_outcome_disagreements(m.risk, m.reversibility, m.on_outcome.model_dump()) == [], tool
    test_spec_worked_examples_agree_with_the_table()


def test_design_records_c11_and_m4b():
    text = SPEC.read_text(encoding="utf-8")
    s57 = text[text.index("### 5.7 "):text.index("### 5.8 ")]
    assert "C11" in s57 and "`scheduler_delete`" in s57 and "`processes_kill`" in s57 and "AWAITING_VM_PROOF" in s57
    s67 = text[text.index("### 6.7 "):text.index("### 6.8 ")]
    assert "so does `snapshot_restore` (D13" in s67 and "Until M4" not in s67


def test_misspelt_precheck_probe_refused_at_load(tmp_path):
    over = {"dispatch_precheck": {"probes": ["proc_alvie"]}}
    with pytest.raises(ValidationError):
        ToolManifest(**BASE, **over)
    write(tmp_path, "one", "t", yaml_of(**over))
    with pytest.raises(ManifestError, match=r"(?s)t\.yaml.*dispatch_precheck"):
        load_manifests(tmp_path)


def _plan(scope):
    return {"probes": ["proc_snapshot"], "scope": [scope]} if scope else None


@pytest.mark.parametrize(("field", "extra", "risk", "scope"), [
    ("dispatch_precheck", {"dispatch_precheck": {"probes": ["proc_alive"]}}, "read", "process:{pid}@{start_time}"),
    ("dispatch_precheck", {"dispatch_precheck": {"probes": ["svc_state"]}}, "write", "service:{name}"),
    ("dispatch_precheck", {"dispatch_precheck": {"probes": ["proc_alive"]}}, "destructive", None),
    ("args_rules.deny_resolved_names", {"args_rules": {"deny_resolved_names": "@lists/critical_processes"}},
     "destructive", "task:{taskPath}{taskName}"),
    ("args_rules.max_targets", {"args_rules": {"max_targets": 5}}, "write", "service:{name}"),
    ("args_rules.max_targets", {"args_rules": {"max_targets": 5}}, "read", "process:{pid}@{start_time}"),
    ("transform", {"transform": {"name_to_pids": True}}, "read", "process:{pid}@{start_time}"),
    ("transform", {"transform": {"name_to_pids": True}}, "destructive", "task:{taskPath}{taskName}"),
])
def test_enforced_fields_refused_where_their_enforcer_never_runs(field, extra, risk, scope):
    """Task 8 review (D26): the precheck runs only in executor.dispatch (never a read) on a task or process target,
    and TargetResolve only on a process target; declared elsewhere a field would count as enforced with nothing
    checking it, so the manifest is refused at load, naming the field."""
    with pytest.raises(ValidationError, match=re.escape(f"t: {field} needs risk other than read")):
        ToolManifest(**{**BASE, "risk": risk, "snapshot": _plan(scope), **extra})


def test_enforced_fields_load_where_their_enforcer_runs():
    ToolManifest(**{**BASE, "risk": "destructive", "snapshot": _plan("task:{taskPath}{taskName}"),
                    "dispatch_precheck": {"probes": ["task_running_instances"]}})
    ToolManifest(**{**BASE, "risk": "destructive", "snapshot": _plan("process:{pid}@{start_time}"),
                    "dispatch_precheck": {"probes": ["proc_alive"]}, "transform": {"name_to_pids": True},
                    "args_rules": {"deny_resolved_names": "@lists/critical_processes", "max_targets": 5}})
    shipped = load_manifests(MANIFEST_ROOT)
    assert shipped[(WAM, "processes_kill")].transform is not None
    assert shipped[(WAM, "scheduler_delete")].dispatch_precheck is not None


# --- M4b-1 Task 9: `implements` (D12, F4) -----------------------------------------------------------------------

_ACTION = {"server": "gavel-actions", "category": "scheduler", "model_visible": False, "risk": "write",
           "implements": "task_restore_xml"}


@pytest.mark.parametrize("over", [
    {"tool": "services_stop", "server": "windows-admin-mcp"},  # a WAM mutating tool
    {"tool": "scheduler_list", "server": "windows-admin-mcp"},  # a WAM read tool
    {"tool": "restore_xml"},  # not action_<a> or sim_action_<a>
    {"tool": "action_other"},  # names another action
    {"tool": "action_task_restore_xml", "model_visible": True},  # visible
    {"tool": "action_task_restore_xml", "risk": "read"},  # not a write
    {"tool": "action_task_restore_xml", "risk": "destructive"},
])
def test_implements_rejected_on_wam_tools(tmp_path, over):
    """F4: `implements` only on a hidden write named action_<a> or sim_action_<a>, never on a WAM tool, so a
    --policies overlay cannot aim a rollback ticket at a WAM tool."""
    fields = {**_ACTION, **over}
    with pytest.raises(ValidationError, match="implements"):
        ToolManifest(**fields)
    write(tmp_path, "d", fields["tool"], yaml.safe_dump(fields))
    with pytest.raises(ManifestError, match="implements"):
        load_manifests(tmp_path)


def test_implements_accepted_on_the_action_tools():
    for tool, server in (("action_task_restore_xml", "gavel-actions"), ("sim_action_task_restore_xml", WAM)):
        assert ToolManifest(**{**_ACTION, "tool": tool, "server": server}).implements == "task_restore_xml"
    shipped = load_manifests(MANIFEST_ROOT)
    assert shipped[("gavel-actions", "action_task_restore_xml")].implements == "task_restore_xml"
    assert shipped[(WAM, "sim_action_task_restore_xml")].implements == "task_restore_xml"
    assert [m.tool for m in shipped.values() if m.implements is not None] == [
        "action_task_restore_xml", "sim_action_task_restore_xml"]

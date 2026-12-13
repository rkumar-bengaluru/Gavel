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
    bad = on_outcome_disagreements("destructive", "snapshot_restore", ok)
    assert len(bad) == 1 and "mismatch" in bad[0]

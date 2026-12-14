"""ManifestArgsDecider and check_args (D3)."""

import asyncio

import pytest

from gavel.intercept.contract import Principal
from gavel.intercept.manifest_args import ManifestArgsDecider, check_args
from gavel.intercept.pdp import AuthzRequest, PolicyDecision
from gavel.policies import shipped_lists
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ToolManifest, load_manifests

WAM = {k[1]: m for k, m in load_manifests(MANIFEST_ROOT).items() if k[0] == "windows-admin-mcp"}
SVC_STOP, KILL, SCHED = WAM["services_stop"], WAM["processes_kill"], WAM["scheduler_delete"]
LISTS = shipped_lists()
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


class _Any:
    def __eq__(self, other):
        return True


ANY = _Any()


def synth(policy, rules=None):
    return ToolManifest.model_validate({"tool": "t", "server": "s", "category": "c", "model_visible": True,
                                        "risk": "write", "args_policy": policy,
                                        **({"args_rules": rules} if rules else {})})


@pytest.mark.parametrize("args,reason", [({}, "arg_required:name"), ({"name": 7}, "arg_pattern:name"),
                                         ({"name": "a b"}, "arg_pattern:name"),
                                         ({"name": "x" * 4097}, "arg_too_long:name")])
def test_services_stop_args_denied(args, reason):
    assert check_args(SVC_STOP, args, LISTS) == PolicyDecision("deny", (reason,), ANY)


def test_type_checked_before_length_and_pattern():
    m = synth({"n": {"type": "string", "pattern": "a+"}, "i": {"type": "integer"}, "b": {"type": "boolean"}})
    assert check_args(m, {"n": 5}, LISTS).rule_ids == ("arg_type:n",)
    assert check_args(m, {"i": True}, LISTS).rule_ids == ("arg_type:i",)
    assert check_args(m, {"b": 1}, LISTS).rule_ids == ("arg_type:b",)
    assert check_args(m, {"n": "a" * 4097}, LISTS).rule_ids == ("arg_too_long:n",)
    assert check_args(m, {"n": "aaa", "i": 3, "b": False}, LISTS).effect == "abstain"


def test_force_true_escalates():
    got = check_args(SVC_STOP, {"name": "Spooler", "force": True}, LISTS)
    assert got == PolicyDecision("escalate", ("escalate_if_true:force",), ANY)
    assert check_args(SVC_STOP, {"name": "Spooler", "force": False}, LISTS).effect == "abstain"
    assert check_args(SVC_STOP, {"name": "Spooler", "force": "true"}, LISTS).rule_ids == ("arg_type:force",)


def test_pid_min_and_type():
    assert check_args(KILL, {"pid": 4}, LISTS).rule_ids == ("arg_range:pid",)
    assert check_args(KILL, {"pid": True}, LISTS).rule_ids == ("arg_type:pid",)
    assert check_args(KILL, {"pid": 5}, LISTS).effect == "abstain"


def test_one_of():
    assert check_args(KILL, {}, LISTS).rule_ids == ("one_of",)
    assert check_args(KILL, {"pid": 9, "name": "x"}, LISTS).rule_ids == ("one_of",)
    assert check_args(KILL, {"pid": 9}, LISTS).effect == "abstain"
    assert check_args(KILL, {"name": "notepad"}, LISTS).effect == "abstain"


def test_escalate_if_matches_ignores_case():
    assert SCHED.args_policy["taskPath"].escalate_if_matches is not None
    got = check_args(SCHED, {"taskName": "t", "taskPath": "\\MICROSOFT\\windows\\a\\"}, LISTS)
    assert (got.effect, got.rule_ids, got.reason) == ("escalate", ("escalate_if_matches:taskPath",), "escalate_if_matches:taskPath")
    assert check_args(SCHED, {"taskName": "t", "taskPath": "\\mine\\"}, LISTS).effect == "abstain"
    m = synth({"p": {"escalate_if_matches": "zzz"}})
    assert check_args(m, {"p": "a" * 4097}, LISTS).rule_ids == ("arg_too_long:p",)  # never given to the regex
    assert check_args(m, {"p": 5}, LISTS).rule_ids == ("escalate_if_matches:p",)  # a non-string counts as a match


def test_enum_range_allow():
    m = synth({"e": {"enum": ["a", 1]}, "r": {"min": 2, "max": 5.5}, "l": {"allow": "@lists/critical_services"}})
    assert check_args(m, {"e": "b"}, LISTS).rule_ids == ("arg_enum:e",)
    assert check_args(m, {"e": True}, LISTS).rule_ids == ("arg_enum:e",)  # True is not 1
    assert check_args(m, {"r": 1}, LISTS).rule_ids == ("arg_range:r",)
    assert check_args(m, {"r": 6}, LISTS).rule_ids == ("arg_range:r",)
    assert check_args(m, {"r": float("nan")}, LISTS).rule_ids == ("arg_range:r",)
    assert check_args(m, {"r": "3"}, LISTS).rule_ids == ("arg_range:r",)
    assert check_args(m, {"l": "nothere"}, LISTS).rule_ids == ("arg_not_allowed:l",)
    assert check_args(m, {"l": 4}, LISTS).rule_ids == ("arg_not_allowed:l",)
    member = next(iter(LISTS.lists["critical_services"]))
    assert check_args(m, {"e": "a", "r": 3, "l": member.upper()}, LISTS).effect == "abstain"
    assert check_args(m, {"e": "b", "r": 1}, LISTS).rule_ids == ("arg_enum:e", "arg_range:r")  # sorted by argument


def test_default_assumed_not_injected():
    m = synth({"f": {"type": "boolean", "default": True, "escalate_if_true": "x"}})
    args = {}
    assert check_args(m, args, LISTS).rule_ids == ("escalate_if_true:f",)
    assert args == {}
    assert check_args(m, {"f": False}, LISTS).effect == "abstain"


def test_deny_beats_escalate():
    got = check_args(SVC_STOP, {"name": "a b", "force": True}, LISTS)
    assert got.effect == "deny"


def test_validators_reject_bad_refs_and_patterns():
    with pytest.raises(ValueError):
        synth({"a": {"allow": "critical_services"}})
    with pytest.raises(ValueError):
        synth({"a": {"escalate_if_matches": "("}})


def test_decider_resolves_manifest_from_action():
    from conftest import registry_of

    reg = registry_of([SVC_STOP])
    d = ManifestArgsDecider(reg)
    assert (d.id, d.version) == ("manifest_args", "1")

    def run(action, args):
        return asyncio.run(d.decide(AuthzRequest(PRINCIPAL, action, {"category": "services", "args": args}, {}, None)))

    assert run("windows-admin-mcp::services_stop", {"name": "Spooler"}).effect == "abstain"
    assert run("windows-admin-mcp::services_stop", {}).rule_ids == ("arg_required:name",)
    assert run("windows-admin-mcp::nope", {}).effect == "deny"
    assert run("windows-admin-mcp::services_stop", "x").effect == "deny"


def test_escalate_if_true_needs_type_boolean():
    with pytest.raises(ValueError, match="escalate_if_true needs type: boolean"):
        synth({"f": {"escalate_if_true": "x"}})
    with pytest.raises(ValueError, match="escalate_if_true needs type: boolean"):
        synth({"f": {"type": "string", "escalate_if_true": "x"}})
    synth({"f": {"type": "boolean", "escalate_if_true": "x"}})

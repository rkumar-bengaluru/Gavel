"""YAML rules and the decider (D4, F23)."""

import asyncio

import pytest

from gavel.intercept.contract import Principal
from gavel.intercept.pdp import AuthzRequest
from gavel.policies import PolicyError, PolicyLists, shipped_lists
from gavel.policies.rules import PolicyRules, YamlRulesDecider, shipped_rules

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


def req(tool, args, *, risk, server="windows-admin-mcp"):
    return AuthzRequest(PRINCIPAL, f"{server}::{tool}", {"category": "c", "args": args},
                        {"risk": risk, "reversibility": None, "args_hash": "x", "run_mode": "live"}, None)


def decide(d, *a, **k):
    return asyncio.run(d.decide(req(*a, **k)))


@pytest.fixture
def d():
    return YamlRulesDecider(shipped_rules(), shipped_lists())


def test_shipped_rules(d):
    got = decide(d, "services_stop", {"name": "LSASS"}, risk="destructive")
    assert got.effect == "deny" and got.rule_ids[:1] == ("R-critical-target",)
    assert decide(d, "scheduler_delete", {"taskPath": "\\microsoft\\windows\\x\\"}, risk="destructive").effect == "escalate"
    assert decide(d, "scheduler_delete", {"taskPath": "\\mine\\x"}, risk="destructive").rule_ids == ("R-destructive-requires-human",)
    assert decide(d, "confirm_action", {}, risk="write").effect == "deny"
    assert decide(d, "services_list", {}, risk="read").effect == "allow"
    assert decide(d, "services_start", {"name": "Spooler"}, risk="write").effect == "abstain"


def test_escalate_rule_ids_are_every_match_in_file_order(d):
    got = decide(d, "scheduler_delete", {"taskPath": "\\Microsoft\\Windows\\x"}, risk="destructive")
    assert got.rule_ids == ("R-destructive-requires-human", "R-os-task-path")


def test_shipped_rules_have_no_lease_rule():
    assert [r.id for r in shipped_rules().rules] == [
        "R-hidden-tools", "R-read-auto", "R-critical-target", "R-destructive-requires-human", "R-os-task-path"]


def test_non_string_value_matches_deny_rule(d):
    assert decide(d, "services_stop", {"name": ["lsass"]}, risk="destructive").effect == "deny"


def test_absent_argument_does_not_match(d):
    assert decide(d, "services_stop", {}, risk="destructive").rule_ids == ("R-destructive-requires-human",)


def _rules(*rules):
    return PolicyRules(1, tuple(rules))


def _rule(rid, when, then):
    from gavel.policies.rules import Rule
    return Rule(rid, when, then)


def test_non_string_value_never_matches_allow_rule():
    dec = YamlRulesDecider(_rules(_rule("A", {"arg": {"name": {"in_list": "l"}}}, "allow")), PolicyLists({"l": ("x",)}))
    assert decide(dec, "t", {"name": "X"}, risk="read").effect == "allow"
    assert decide(dec, "t", {"name": ["x"]}, risk="read").effect == "abstain"


class _Spy:
    calls = 0

    def search(self, s):
        type(self).calls += 1


async def test_over_long_value_never_allowed():  # F23
    _Spy.calls = 0  # class-level counter: reset per test
    long = "a" * 4097
    deny_rule = _rule("D", {"arg": {"p": {"matches": "zzz"}}}, "deny")
    allow_rule = _rule("A", {"arg": {"p": {"matches": "a"}}}, "allow")
    dec = YamlRulesDecider(_rules(allow_rule, deny_rule), PolicyLists({}))
    for c in dec._compiled:
        c.args[0].pattern = _Spy()
    got = await dec.decide(req("t", {"p": long}, risk="read"))
    assert got.effect == "deny" and got.rule_ids == ("D",) and _Spy.calls == 0
    only_allow = YamlRulesDecider(_rules(allow_rule), PolicyLists({}))
    only_allow._compiled[0].args[0].pattern = _Spy()
    assert (await only_allow.decide(req("t", {"p": long}, risk="read"))).effect == "abstain" and _Spy.calls == 0
    assert (await only_allow.decide(req("t", {"p": "a" * 4096}, risk="read"))).effect == "abstain"  # spy, within the cap
    assert _Spy.calls == 1


def test_equals_and_matches_are_typed_and_case_insensitive():
    dec = YamlRulesDecider(_rules(
        _rule("E", {"arg": {"n": {"equals": 5}}}, "escalate"),
        _rule("M", {"arg": {"s": {"matches": "^ab"}}}, {"deny": "no ab"})), PolicyLists({}))
    assert decide(dec, "t", {"n": 5}, risk="read").effect == "escalate"
    assert decide(dec, "t", {"n": True}, risk="read").effect == "abstain"
    got = decide(dec, "t", {"s": "ABc"}, risk="read")
    assert got.effect == "deny" and got.reason == "no ab"


def test_server_prefix_and_risk_conditions():
    dec = YamlRulesDecider(_rules(_rule("S", {"server": "x", "tool_prefix": "a_", "risk_in": ["write"]}, "deny")),
                           PolicyLists({}))
    assert decide(dec, "a_b", {}, risk="write", server="x").effect == "deny"
    assert decide(dec, "a_b", {}, risk="write", server="y").effect == "abstain"
    assert decide(dec, "b_b", {}, risk="write", server="x").effect == "abstain"
    assert decide(dec, "a_b", {}, risk="read", server="x").effect == "abstain"


HEAD = "version: 1\nrules:\n"
BAD = {
    "unknown_key": HEAD + "  - {id: R, when: {bogus: 1}, then: deny}\n",
    "session_lease": HEAD + "  - {id: R, when: {session_lease: diagnose, risk_in: [write]}, then: deny}\n",
    "missing_list": HEAD + "  - {id: R, when: {arg: {name: {in_list: nope}}}, then: deny}\n",
    "bad_regex": HEAD + "  - {id: R, when: {arg: {name: {matches: '('}}}, then: deny}\n",
    "bad_then": HEAD + "  - {id: R, when: {risk: read}, then: maybe}\n",
    "no_version": "rules:\n  - {id: R, when: {risk: read}, then: deny}\n",
    "empty_when": HEAD + "  - {id: R, when: {}, then: deny}\n",
    "dup_id": HEAD + "  - {id: R, when: {risk: read}, then: deny}\n  - {id: R, when: {risk: write}, then: deny}\n",
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_rules_load_refusals(tmp_path, name):
    p = tmp_path / "rules.yaml"
    p.write_text(BAD[name], encoding="utf-8")
    with pytest.raises(PolicyError, match="rules.yaml"):
        PolicyRules.load(p, PolicyLists({"l": ("x",)}))


def test_rules_hash_is_stable_and_content_sensitive():
    base = shipped_rules()
    assert len(base.hash()) == 64 and base.hash() == shipped_rules().hash()
    assert PolicyRules(1, base.rules[:-1]).hash() != base.hash()


def test_rules_yaml_duplicate_key_refused(tmp_path):
    """Final review I4: a repeated key in rules.yaml (here a second `then` that would turn a deny into an allow) is
    refused, never silently kept last."""
    p = tmp_path / "rules.yaml"
    p.write_text("version: 1\nrules:\n  - id: R-x\n    when: {risk: destructive}\n    then: deny\n    then: allow\n",
                 encoding="utf-8")
    with pytest.raises(PolicyError, match="duplicate key"):
        PolicyRules.load(p, PolicyLists({"l": ("x",)}))


def test_lists_yaml_duplicate_key_refused(tmp_path):
    """Final review I4: a list named twice in lists.yaml (the second would replace the first) is refused."""
    p = tmp_path / "lists.yaml"
    p.write_text("critical_services: [lsass, csrss]\ncritical_services: [spooler]\n", encoding="utf-8")
    with pytest.raises(PolicyError, match="duplicate key"):
        PolicyLists.load(p)

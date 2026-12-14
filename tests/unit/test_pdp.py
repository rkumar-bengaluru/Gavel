"""The PDP protocol (D2): deny-overrides combine and the request builder."""

from gavel.intercept.contract import InterceptContext, Principal, ToolCall
from gavel.intercept.pdp import PolicyDecision, authz_request, combine
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


def allow(rid, reason=""):
    return PolicyDecision("allow", (rid,), reason)


def escalate(rid, reason=""):
    return PolicyDecision("escalate", (rid,), reason)


def deny(rid, reason=""):
    return PolicyDecision("deny", (rid,), reason)


def test_combine_deny_overrides():
    assert combine([allow("A"), escalate("E"), deny("D")]).effect == "deny"
    assert combine([allow("A"), escalate("E")]).effect == "escalate"
    assert combine([allow("A")]).effect == "allow"
    assert combine([]).effect == "abstain"
    assert combine([PolicyDecision("abstain")]).effect == "abstain"


def test_combine_merges_rule_ids_in_decider_order():  # P8
    got = combine([escalate("E1", reason="r1"), allow("A"), escalate("E2", reason="r2")])
    assert got.rule_ids == ("E1", "E2") and got.reason == "r1; r2"


def test_authz_request_fields():
    m = ToolManifest(tool="services_stop", server="windows-admin-mcp", risk="destructive", category="services",
                     model_visible=True, reversibility="inverse_op")
    call = ToolCall("c1", "windows-admin-mcp", "services_stop", {"name": "Spooler"}, "h" * 64, m)
    ctx = InterceptContext(hook="pre_tool_call", run_id="r", step_id="s", seq=1, mode="live", principal=PRINCIPAL,
                           actor="a", on_behalf_of="u", tool=call)
    r = authz_request(call, ctx)
    assert r.principal is PRINCIPAL and r.action == "windows-admin-mcp::services_stop"
    assert r.resource == {"category": "services", "args": {"name": "Spooler"}}
    assert r.context == {"risk": "destructive", "reversibility": "inverse_op", "args_hash": "h" * 64, "run_mode": "live"}

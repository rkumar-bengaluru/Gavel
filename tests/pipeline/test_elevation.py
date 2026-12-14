"""Mutations refuse to run unelevated (M4b-1 Task 8; D25, F20, P16): before approval (ElevationDecider, the third
PolicyGate decider) and at dispatch (the precheck backstop), from the recorded startup host_info read."""

from __future__ import annotations

import pytest
from test_rollback import _live_run, _replay, _script, _start
from test_safe_change import STOP_SPOOLER, Rig

from gavel.core import kinds
from gavel.intercept.elevation import ElevationDecider, host_facts
from gavel.intercept.pdp import AuthzRequest

TEXT = "the target is not elevated; Gavel will not run a change there"


def _decisions(r: Rig, interceptor: str) -> list[dict]:
    return [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == interceptor]


@pytest.mark.parametrize("elevated", [False, None, "yes"])
async def test_not_elevated_refuses_mutations(tmp_path, elevated):
    """F20: elevated false, no sim_probe_host_info served (None), or a non-bool ("yes"): services_stop is denied
    policy:not_elevated before approval; services_list still runs."""
    r = await _start(Rig(tmp_path, elevated=elevated))
    try:
        (stop,) = await r.batch(STOP_SPOOLER)
        (listed,) = await r.batch(("services_list", {}), step="step-2")
    finally:
        await r.pipeline.aclose()
    assert stop.text == TEXT and stop.is_error
    (gate,) = [d for d in _decisions(r, "policy_gate@1") if d["tool"] == "services_stop"]
    assert (gate["verdict"], gate["reason"]) == ("Deny", "policy:not_elevated")
    assert not r.approvals.cards
    assert not [e for e in r.model_dispatches() if e.payload["tool"] == "services_stop"]
    assert not listed.is_error, listed.text
    assert r.executor.host_elevated("windows-admin-mcp") is (False if elevated is False else None)


@pytest.mark.parametrize("elevated", [False, None])
async def test_shadowed_policy_gate_backstopped_at_dispatch(tmp_path, elevated):
    """With PolicyGate in shadow (a bench run), the precheck refuses not_elevated at dispatch: nothing is sent."""
    r = await _start(Rig(tmp_path, elevated=elevated, run_mode="bench", shadow=("policy_gate",)))
    try:
        (stop,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert stop.text == TEXT
    assert [d["reason"] for d in _decisions(r, "precheck@1")] == ["not_elevated"]
    assert not [e for e in r.model_dispatches() if e.payload["tool"] == "services_stop"]
    assert not r.events(kinds.LEDGER_OPENED)


async def test_elevated_scenario_allows_mutations(tmp_path):
    r = await _start(Rig(tmp_path))
    try:
        (stop,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert len(r.approvals.cards) == 1 and r.executor.host_elevated("windows-admin-mcp") is True
    assert stop.verification == "verified", stop.text
    reads = [e.payload["tool"] for e in r.events(kinds.TOOL_DISPATCHED) if e.payload.get("reason") == "startup"]
    assert "sim_probe_host_info" in reads


async def test_not_elevated_replays_equal(tmp_path):
    """The recorded host_info read drives replay: the same denial, and no read of the machine."""
    r = Rig(tmp_path, elevated=False, script=_script(STOP_SPOOLER))
    await _live_run(r, "stop the spooler")
    assert [d["reason"] for d in _decisions(r, "policy_gate@1") if d["tool"] == "services_stop"] == \
        ["policy:not_elevated"]
    report = await _replay(tmp_path, r, "stop the spooler")
    assert report.equal, report.first_diff


def test_host_facts_which_read_counts():
    reads = {
        "windows-admin-mcp/sim_probe_host_info": {"text": '{"elevated": true}', "is_error": False},
        "gavel-probes/probe_host_info": {"text": '{"elevated": false, "os_build": 1}', "is_error": False},
        "windows-admin-mcp/config_get": {"text": "{}", "is_error": False},
    }
    assert host_facts(reads) == {"windows-admin-mcp": {"elevated": True},
                                 "gavel-probes": {"elevated": False, "os_build": 1}}
    assert host_facts({"w/sim_probe_host_info": {"text": "", "is_error": True, "refused": "read_only_host"}}) == \
        {"w": {}}
    assert host_facts({"w/sim_probe_host_info": {"text": "", "is_error": True, "refused": "not_defined"}}) == {}
    assert host_facts({"w/sim_probe_host_info": {"text": "[1]", "is_error": False}}) == {"w": {}}

    from gavel.change.executor import InProcessChangeExecutor
    from gavel.tools.registry import ToolRegistry

    ex = InProcessChangeExecutor(ToolRegistry({}, {}))
    assert ex.host_elevated("windows-admin-mcp") is None  # no read at all
    ex.set_host_facts("gavel-probes", {"elevated": True})
    assert ex.host_elevated("windows-admin-mcp") is True  # real WAM: the probes server's read counts
    ex.set_host_facts("windows-admin-mcp", {})  # its own read failed: that read counts, and says nothing
    assert ex.host_elevated("windows-admin-mcp") is None
    ex.set_host_facts("windows-admin-mcp", {"elevated": 1})
    assert ex.host_elevated("windows-admin-mcp") is None


async def test_elevation_decider_abstains_for_reads():
    class Ex:
        def host_elevated(self, server):
            return None

    def req(risk):
        return AuthzRequest(None, "windows-admin-mcp::t", {}, {"risk": risk}, None)  # type: ignore[arg-type]

    d = ElevationDecider(Ex())
    assert (d.id, d.version) == ("host_elevation", "1")
    assert (await d.decide(req("read"))).effect == "abstain"
    denied = await d.decide(req("write"))
    assert (denied.effect, denied.rule_ids, denied.reason) == ("deny", ("not_elevated",), TEXT)

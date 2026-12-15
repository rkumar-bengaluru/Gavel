"""Task 19: BenchApprovalPort, the bench's stand-in for the human (M6 D15; Owner question 7; F16, P25)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
import yaml

from gavel.approval.cards import _reason_text
from gavel.bench.task_load import SCENARIOS_DIR
from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.contract import ApprovalCard, Escalate, Hook, InterceptContext, Principal, ToolCall
from gavel.models.base import ToolCallReq
from gavel.study.approvals import BENCH_APPROVABLE, BenchApprovalPort
from gavel.tools import local_registry
from gavel.tools.servers import ServerSpec, winsim_spec

WAM = "windows-admin-mcp"
SCENARIO = SCENARIOS_DIR / "catalogue_basic.yaml"
SERVERS = [winsim_spec(SCENARIO, 7, catalogue="full")]
CATALOGUE = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "wam_catalogue.json"


def _card(reasons, *, tool="services_stop", kind="pre_execution", options=("approve", "edit", "reject")):
    return ApprovalCard(tool=tool, args={"name": "Spooler"}, args_hash="h", reasons=tuple(reasons), label="l",
                        kind=kind, options=tuple(options))


def _arg_variants(schema: dict, service: str) -> list[dict]:
    """{"name": service} with every optional boolean argument absent, true or false."""
    flags = [k for k, v in schema.get("properties", {}).items() if v.get("type") == "boolean" and k != "name"]
    out = []
    for values in itertools.product((None, True, False), repeat=len(flags)):
        out.append({"name": service, **{f: v for f, v in zip(flags, values, strict=True) if v is not None}})
    return out


async def _gate_reasons() -> set[str]:
    """Every escalation reason ApprovalGate and PolicyGate return for services_start/services_stop over the
    catalogue_basic services, evaluated on the real gates and the shipped registry (P25)."""
    registry = local_registry(SERVERS, artifacts=True, core=True)
    services = [s["name"] for s in yaml.safe_load(SCENARIO.read_text(encoding="utf-8"))["services"]]
    principal = Principal(user="u", host="h", elevation="standard", session_id="s")
    reasons: set[str] = set()
    for tool in ("services_start", "services_stop"):
        manifest = registry.manifests[(WAM, tool)]
        (schema,) = [d["inputSchema"] for d in json.loads(CATALOGUE.read_text(encoding="utf-8")) if d["name"] == tool]
        for service in services:
            for args in _arg_variants(schema, service):
                call = ToolCall.from_req(ToolCallReq(id="c1", name=tool, args=args), manifest)
                ctx = InterceptContext(Hook.PRE_TOOL_CALL, "r", "step-1", 1, "live", principal, "agent", "user:u",
                                       tool=call)
                for gate in (ApprovalGate(registry), PolicyGate(registry)):
                    verdict = await gate.evaluate(ctx)
                    if isinstance(verdict, Escalate):
                        reasons.add(verdict.reason)
    return reasons


def test_real_host_error_card_reason_is_not_approvable():
    """Minor 6: build_card rewrites a host_error: reason to the sentence a human reads; that form is not approvable."""
    text = _reason_text("host_error:arg_validate")
    assert text.startswith("Validation did not run (") and text not in BENCH_APPROVABLE


async def test_bench_port_allowlist_exact():
    """F16, P25: the allow-list is exactly what the two gates emit for the services tools; anything else rejects."""
    assert await _gate_reasons() == set(BENCH_APPROVABLE)
    port = BenchApprovalPort(SERVERS, [])
    for reason in sorted(BENCH_APPROVABLE):
        decision = await port.request(_card([reason]))
        assert (decision.action, decision.edited_args) == ("approve", None)
    approved = await port.request(_card(sorted(BENCH_APPROVABLE), tool="services_start"))
    assert approved.action == "approve" and approved.edited_args is None  # approve never edits args
    for bad in (["policy:R-critical-target"], ["host_error:timeout"], ["semantic_transform:name"], ["other"],
                ["destructive tool", "host_error:x"], ["destructive tool", "semantic_transform:name"], [],
                ["destructive tool", "policy:R-destructive-requires-human "],
                [_reason_text("host_error:arg_validate"), "destructive tool"]):  # the card's real host-error form
        assert (await port.request(_card(bad))).action == "reject", bad
    # Only the services tools, only before execution, and only when approve is offered.
    assert (await port.request(_card(["destructive tool"], tool="scheduler_delete"))).action == "reject"
    assert (await port.request(_card(["destructive tool"], kind="post_execution"))).action == "reject"
    assert (await port.request(_card(["destructive tool"], options=("edit", "reject")))).action == "reject"
    assert len(port.rejected) == 12


async def test_bench_port_rejects_pick_and_counts_deferral():
    deferrals: list[str] = []
    port = BenchApprovalPort(SERVERS, deferrals)
    pick = _card(["pick_target:name"], options=("edit", "reject"))
    decision = await port.request(pick)
    assert (decision.action, decision.edited_args) == ("reject", None)
    mixed = await port.request(_card(["destructive tool", "clarify:name"]))
    assert mixed.action == "reject"
    assert deferrals == ["services_stop: pick_target:name", "services_stop: clarify:name"]
    assert (await port.request(_card(["host_error:x"]))).action == "reject" and len(deferrals) == 2  # not a pick


def _spec(impl: str) -> ServerSpec:
    return ServerSpec(name=WAM, impl=impl, executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=1.0)


@pytest.mark.parametrize("servers", [[_spec("wam")], [*SERVERS, _spec("wam")], [_spec("probes")], []])
def test_bench_port_refuses_non_winsim(servers):
    with pytest.raises(ValueError, match="winsim"):
        BenchApprovalPort(servers, [])

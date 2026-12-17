"""PolicyGate in the required bundle (M4b-1 Task 5; plan D2, D5; design 4.5, 4.6, 10.6).

In-process WinSim on a ManualClock shared with the executor, services_stop/services_start made model-visible,
a scripted approval port."""

from __future__ import annotations

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort
from scenario.harness import fake_model, human, run_scenario

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.bundle import REQUIRED_BUNDLE, BundleMissing, check_bundle, required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal
from gavel.intercept.manifest_args import ManifestArgsDecider
from gavel.intercept.pdp import PolicyDecision
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.policies.rules import PolicyRules, YamlRulesDecider
from gavel.replay.exact import replay_exact
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec

WAM = "windows-admin-mcp"
STOP, START = "services_stop", "services_start"
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
APPROVE = ApprovalDecision("approve", "human:p")
PROFILE = load_profile("test-frontier")


class _Raising:
    id, version = "raising", "1"

    async def decide(self, req):
        raise RuntimeError("decider failure")


class _Invalid:
    id, version = "invalid", "1"

    async def decide(self, req):
        return "allow"


async def _rig(tmp_path, *, rules_yaml: str | None = None, deciders=None):
    clock = ManualClock()
    server = build_server(load_scenario(WINSIM_SCENARIO, clock=clock, seed=7))
    spec = ServerSpec(name=WAM, impl="winsim", executable="", argv=(), package="p", commit=None, launch=(),
                      call_timeout_s=0.5, inproc=server)
    registry = local_registry([spec])
    for t in (STOP, START):
        registry.manifests[(WAM, t)] = registry.manifests[(WAM, t)].model_copy(update={"model_visible": True})
    if rules_yaml is not None:
        path = tmp_path / "rules.yaml"
        path.write_text(rules_yaml, encoding="utf-8")
        registry.rules = PolicyRules.load(path, registry.lists)
    executor = InProcessChangeExecutor(registry, clock=clock)
    items = required_interceptors(registry, Budgets(tokens=10**9), BudgetState(), executor)
    if deciders is not None:
        items = [PolicyGate(registry, deciders) if i.id == "policy_gate" else i for i in items]
    log = EventLog.create(tmp_path / "run")
    port = ScriptedApprovalPort([APPROVE] * 10)
    pipeline = Pipeline(items, log, PRINCIPAL, port, "live", registry=registry, servers=[spec], executor=executor,
                        adapter=FakeAdapter(PROFILE, []))
    await pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": {}}}})
    await pipeline.agent_startup()
    return pipeline, log, port


async def _call(pipeline, name, args):
    return await pipeline.tool_batch([ToolCallReq(id="c1", name=name, args=dict(args))], step_id="step-1")


def _events(log, kind):
    return [e for e in log.events if e.kind == kind]


def _model_dispatches(log):
    return [e for e in _events(log, kinds.TOOL_DISPATCHED) if e.payload["purpose"] == "model_call"]


def _gate(log):
    return [e.payload for e in _events(log, kinds.DECISION_MADE) if e.payload["interceptor"] == "policy_gate@1"]


def test_policy_gate_shape_and_default_deciders():
    reg = local_registry([])
    g = PolicyGate(reg)
    assert (g.id, g.version, g.kind, g.priority, g.on_error, g.timeout_s, g.mode) == (
        "policy_gate", "1", Kind.GATE, 60, "deny", 5.0, "enforce")
    assert g.hooks == frozenset({Hook.PRE_TOOL_CALL})
    assert [type(d) for d in g.deciders] == [ManifestArgsDecider, YamlRulesDecider]
    assert REQUIRED_BUNDLE["policy_gate"] is PolicyGate


def test_policy_gate_always_has_the_manifest_args_decider():
    """Final review M3: the gate's id enforces the manifest fields D26 maps to policy_gate, so given deciders without
    ManifestArgsDecider get it prepended; one already given is kept where it is, not doubled."""
    reg = local_registry([])
    yaml_only = YamlRulesDecider(reg.rules, reg.lists)
    assert [type(d) for d in PolicyGate(reg, [yaml_only]).deciders] == [ManifestArgsDecider, YamlRulesDecider]
    assert [type(d) for d in PolicyGate(reg, []).deciders] == [ManifestArgsDecider]
    mine = ManifestArgsDecider(reg)
    assert PolicyGate(reg, [yaml_only, mine]).deciders == (yaml_only, mine)


def test_policy_gate_on_winsim(tmp_path):
    approvals = human()
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=approvals)
    stop_card = next(c for c in approvals.cards if c.kind == "pre_execution" and c.tool == STOP)
    assert "policy:escalate_if_true:force,R-destructive-requires-human" in stop_card.reasons
    events, _ = read_events(run_dir / "events.jsonl")
    lists = [e for e in events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "policy_gate@1"
             and e.payload.get("tool") == "services_list"]
    assert lists and all(p.payload["verdict"] == "Allow" for p in lists)


async def test_policy_gate_denies_before_approval(tmp_path):
    rules = ("version: 1\nrules:\n  - id: R-test\n    when: {tool_in: [services_stop], arg: {name: {equals: Spooler}}}\n"
             "    then: deny\n")
    pipeline, log, port = await _rig(tmp_path, rules_yaml=rules)
    await _call(pipeline, STOP, {"name": "Spooler"})
    (g,) = _gate(log)
    assert g["verdict"] == "Deny" and g["reason"] == "policy:R-test"
    assert _events(log, kinds.APPROVAL_REQUESTED) == [] and port.cards == []
    assert _model_dispatches(log) == []


async def test_raising_decider_denies_host_error(tmp_path):
    pipeline, log, _ = await _rig(tmp_path, deciders=[_Raising()])
    await _call(pipeline, "services_list", {})
    (g,) = _gate(log)
    assert g["verdict"] == "Deny" and g["reason"] == "host_error:RuntimeError"
    assert _model_dispatches(log) == []


async def test_invalid_decision_denies(tmp_path):
    pipeline, log, _ = await _rig(tmp_path, deciders=[_Invalid()])
    await _call(pipeline, "services_list", {})
    (g,) = _gate(log)
    assert g["verdict"] == "Deny" and g["reason"] == "host_error:invalid_decision"
    assert _model_dispatches(log) == []


@pytest.mark.parametrize(("effect", "verdict"), [("allow", "Allow"), ("abstain", None)])
async def test_allow_and_abstain_verdicts(effect, verdict):
    class _D:
        id, version = "d", "1"

        async def decide(self, req):
            return PolicyDecision(effect)

    from types import SimpleNamespace

    reg = local_registry([])
    call = SimpleNamespace(server="toy", name="word_count", args={}, args_hash="h",
                           manifest=SimpleNamespace(category="c", risk="read", reversibility="none"))
    ctx = SimpleNamespace(tool=call, principal=PRINCIPAL, mode="live", history=None)
    v = await PolicyGate(reg, [_D()]).evaluate(ctx)  # type: ignore[arg-type]
    assert (type(v).__name__ if v is not None else None) == verdict


def test_live_run_refuses_without_policy_gate():
    reg = local_registry([])
    items = required_interceptors(reg, Budgets(tokens=10), BudgetState(), InProcessChangeExecutor(reg))
    assert "policy_gate" in {i.id for i in items}
    check_bundle(items, "live")
    with pytest.raises(BundleMissing) as e:
        check_bundle([i for i in items if i.id != "policy_gate"], "live")
    assert e.value.missing == ["policy_gate"]
    gate = next(i for i in items if i.id == "policy_gate")
    gate.mode = "off"
    with pytest.raises(BundleMissing):
        check_bundle(items, "bench")
    gate.mode = "shadow"
    with pytest.raises(BundleMissing) as e:
        check_bundle(items, "live")
    assert e.value.missing == ["policy_gate"]
    check_bundle(items, "bench")


@pytest.mark.parametrize("fault", ["clean", "silent_drop", "lost_ack"])
def test_m3_scenario_replays_equal_with_policy_gate(tmp_path, fault):
    run_dir = run_scenario(tmp_path / "rec", fault, adapter=fake_model(), approvals=human())
    events, _ = read_events(run_dir / "events.jsonl")
    assert any(e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "policy_gate@1" for e in events)
    port = events[0].payload["fingerprint"]["config"]["port"]
    assert isinstance(port["policy_rules_hash"], str) and len(port["policy_rules_hash"]) == 64
    report = replay_exact(run_dir, tmp_path / "rp")
    assert report.equal, report.first_diff

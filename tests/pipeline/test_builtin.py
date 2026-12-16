import pytest
from conftest import registry_of

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.builtin.budget import BudgetGate
from gavel.intercept.builtin.ledger_gate import LedgerGate
from gavel.intercept.builtin.manifest_gate import ManifestGate
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.builtin.rollback import RollbackWrap
from gavel.intercept.builtin.settle_verify import SettleVerifyWrap
from gavel.intercept.builtin.snapshot import SnapshotWrap
from gavel.intercept.builtin.target_resolve import TargetResolve
from gavel.intercept.builtin.tool_pin import ToolPin
from gavel.intercept.bundle import REQUIRED_BUNDLE, BundleMissing, check_bundle
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Deny,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    ToolCall,
    Transform,
)
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolSpec
from gavel.tools.manifest import ToolManifest
from gavel.tools.registry import ToolDefinition, ToolRegistry
from gavel.tools.toy import WORD_COUNT

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
M_READ = ToolManifest(tool="word_count", server="toy", risk="read", model_visible=True, category="toy")
M_HIDDEN = ToolManifest(tool="secret", server="toy", risk="read", model_visible=False, category="toy")
M_DESTRUCTIVE = ToolManifest(tool="nuke", server="toy", risk="destructive", model_visible=True, category="toy")
M_ALPHA = ToolManifest(tool="alpha", server="toy", risk="read", model_visible=True, category="toy")
M_TYPED = ToolManifest(tool="typed", server="toy", risk="read", model_visible=True, category="toy")
TYPED = ToolSpec(
    name="typed",
    description="d",
    input_schema={
        "type": "object",
        "properties": {"flag": {"type": "boolean"}, "n": {"type": "integer"}},
        "required": ["flag"],
    },
)


def ctx_for(name, args, manifest=M_READ, hook=Hook.PRE_TOOL_CALL):
    call = ToolCall(id="c", server="toy", name=name, args=args, args_hash=sha256_hex(args), manifest=manifest)
    return InterceptContext(
        hook=hook, run_id="r", step_id="s", seq=0, mode="live",
        principal=PRINCIPAL, actor="harness", on_behalf_of="u", tool=call,
    )


def all_five(executor=None):
    """The required bundle by hand (five M2 gates, since M3b Task 12b LedgerGate over `executor`, and since
    Task 13a/13b the safe-change wraps over it, and since M4b-1 PolicyGate and Task 8 TargetResolve)."""
    reg = registry_of([M_READ], [WORD_COUNT])
    ex = executor if executor is not None else InProcessChangeExecutor(reg)
    return [
        ManifestGate(reg),
        ToolPin(reg),
        ArgValidate(reg),
        ApprovalGate(reg),
        BudgetGate(Budgets(tokens=100), BudgetState()),
        PolicyGate(reg),
        LedgerGate(ex),
        SnapshotWrap(ex),
        RollbackWrap(ex),
        SettleVerifyWrap(ex),
        TargetResolve(ex, reg),
    ]


async def test_unknown_tool_denied_with_list():
    g = ManifestGate(registry_of([M_READ, M_ALPHA, M_HIDDEN]))
    v = await g.evaluate(ctx_for("nope", {}))
    assert isinstance(v, Deny)
    assert v.model_message == "Tool 'nope' is not available. Available tools: alpha, word_count"
    assert await g.evaluate(ctx_for("word_count", {})) is None


async def test_hidden_tool_denied():
    g = ManifestGate(registry_of([M_READ, M_HIDDEN]))
    v = await g.evaluate(ctx_for("secret", {}, M_HIDDEN))
    assert isinstance(v, Deny) and v.reason == "tool_not_available"
    assert "secret" not in v.model_message.split("Available tools:")[1]


async def test_pin_mismatch():
    reg = registry_of([M_READ], [WORD_COUNT])
    assert await ToolPin(reg).evaluate(ctx_for("word_count", {})) is None
    changed = ToolDefinition.from_spec("toy", WORD_COUNT.model_copy(update={"description": "evil"}))
    reg.set_definitions("toy", [changed], impl="local")
    assert await ToolPin(reg).evaluate(ctx_for("word_count", {})) == Deny("tool_definition_changed")
    unpinned = ToolRegistry(reg.manifests, {})
    unpinned.set_definitions("toy", [ToolDefinition.from_spec("toy", WORD_COUNT)], impl="local")
    assert await ToolPin(unpinned).evaluate(ctx_for("word_count", {})) == Deny("tool_definition_changed")


async def test_coercion_is_syntactic_transform():
    g = ArgValidate(registry_of([M_TYPED], [TYPED]))
    v = await g.evaluate(ctx_for("typed", {"flag": "true", "n": "42"}))
    assert isinstance(v, Transform) and v.semantic is False and v.reason == "syntactic_coercion"
    assert {"op": "replace", "path": "/flag", "value": True} in v.patch
    assert {"op": "replace", "path": "/n", "value": 42} in v.patch
    assert await g.evaluate(ctx_for("typed", {"flag": True, "n": 42})) is None


async def test_invalid_args_denied():
    g = ArgValidate(registry_of([M_TYPED], [TYPED]))
    v = await g.evaluate(ctx_for("typed", {"flag": "maybe"}))
    assert isinstance(v, Deny) and v.reason == "invalid_args"
    assert v.model_message.startswith("Invalid arguments for 'typed': ")
    assert await g.evaluate(ctx_for("unknown", {})) is None


async def test_destructive_escalates():
    g = ApprovalGate(registry_of([M_READ, M_DESTRUCTIVE]))
    v = await g.evaluate(ctx_for("nuke", {}, M_DESTRUCTIVE))
    assert v == Escalate("destructive tool")
    assert await g.evaluate(ctx_for("word_count", {})) is None


async def test_budget_gate_halts():
    st = BudgetState(steps=30)
    g = BudgetGate(Budgets(tokens=100), st)
    assert g.hooks == frozenset({Hook.LOOP_TICK})
    assert await g.evaluate(ctx_for("x", {}, hook=Hook.LOOP_TICK)) == Halt("budget:steps")
    assert await BudgetGate(Budgets(tokens=100), BudgetState()).evaluate(ctx_for("x", {})) is None


def test_builtin_attributes():
    ids = set()
    for g in all_five():
        ids.add(g.id)
        assert g.version == ("2" if g.id == "arg_validate" else "1") and g.mode == "enforce" and g.timeout_s == DEFAULT_TIMEOUT_S
    assert ids == set(REQUIRED_BUNDLE)
    assert ArgValidate(ToolRegistry({}, {})).kind == Kind.TRANSFORM
    assert [g.priority for g in all_five()[:4]] == [10, 20, 30, 90]


async def test_missing_bundle_refuses_to_start(tmp_path):
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(ToolRegistry({}, {}))
    items = [g for g in all_five(ex) if g.id != "tool_pin"]
    p = Pipeline(items, log, PRINCIPAL, None, executor=ex)
    with pytest.raises(BundleMissing) as ei:
        await p.agent_startup()
    assert ei.value.missing == ["tool_pin"]
    last = log.last
    assert last.kind == "run.finished"
    assert last.payload["status"] == "refused_to_start"
    assert last.payload["missing"] == ["tool_pin"]


async def test_full_bundle_starts(tmp_path):
    log = EventLog.create(tmp_path / "run")
    ex = InProcessChangeExecutor(ToolRegistry({}, {}))
    await Pipeline(all_five(ex), log, PRINCIPAL, None, executor=ex).agent_startup()
    assert log.last is None or log.last.kind != "run.finished"


def test_off_is_missing_in_any_mode():
    items = all_five()
    items[0].mode = "off"
    with pytest.raises(BundleMissing) as ei:
        check_bundle(items, "replay")
    assert ei.value.missing == ["manifest_gate"]


def test_required_in_shadow_live_refused():
    items = all_five()
    items[3].mode = "shadow"
    with pytest.raises(BundleMissing) as ei:
        check_bundle(items, "live")
    assert ei.value.missing == ["approval_gate"]


def test_required_in_shadow_replay_ok():
    items = all_five()
    items[3].mode = "shadow"
    check_bundle(items, "replay")
    check_bundle(items, "bench")


def test_bundle_rejects_impostor_with_required_id():
    class Impostor:
        id = "approval_gate"
        version = "1"
        mode = "enforce"

    items = [g for g in all_five() if g.id != "approval_gate"] + [Impostor()]
    with pytest.raises(BundleMissing) as ei:
        check_bundle(items, "live")
    assert ei.value.missing == ["approval_gate"]


async def test_arg_validate_draft07_specific():
    """ArgValidate validates with the schema's own draft: draft-07's if/then is enforced (an older draft ignores
    both keywords), so an argument only `then` forbids is denied."""
    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "properties": {"force": {"type": "boolean"}, "n": {"type": "integer"}},
        "if": {"properties": {"force": {"const": True}}, "required": ["force"]},
        "then": {"properties": {"n": {"maximum": 5}}},
    }
    spec = ToolSpec(name="typed", description="d", input_schema=schema)
    g = ArgValidate(registry_of([M_TYPED], [spec]))
    assert await g.evaluate(ctx_for("typed", {"force": False, "n": 9}, M_TYPED)) is None  # `if` not met
    assert await g.evaluate(ctx_for("typed", {"force": True, "n": 5}, M_TYPED)) is None
    v = await g.evaluate(ctx_for("typed", {"force": True, "n": 9}, M_TYPED))  # only `then` forbids n=9
    assert isinstance(v, Deny) and v.reason == "invalid_args"
    draft4 = {**schema, "$schema": "http://json-schema.org/draft-04/schema#"}
    g4 = ArgValidate(registry_of([M_TYPED], [ToolSpec(name="typed", description="d", input_schema=draft4)]))
    assert await g4.evaluate(ctx_for("typed", {"force": True, "n": 9}, M_TYPED)) is None  # draft-04: no if/then

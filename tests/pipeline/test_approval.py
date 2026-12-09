
from conftest import ScriptedApprovalPort
from rich.console import Console

from gavel.approval.cards import build_card
from gavel.approval.cli import CLIApprovalPort
from gavel.approval.port import ApprovalDecision
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    Allow,
    ApprovalCard,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    ToolCall,
)
from gavel.intercept.pipeline import Pipeline
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


class G:
    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 10

    def __init__(self, id, fn):
        self.id = id
        self.fn = fn

    async def evaluate(self, ctx):
        return self.fn(ctx.tool.args)


def make_call(args):
    m = ToolManifest(tool="t", server="s", risk="destructive", model_visible=True, category="c")
    return ToolCall(id="c1", server="s", name="t", args=args, args_hash=sha256_hex(args), manifest=m)


def make_ctx():
    return InterceptContext(
        hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="st", seq=0, mode="live",
        principal=PRINCIPAL, actor="harness", on_behalf_of="u",
    )


def esc_unless_safe(args):
    return None if args.get("safe") else Escalate("needs human")


def make_pipeline(tmp_path, gates, decisions, **kw):
    log = EventLog.create(tmp_path / "run")
    port = ScriptedApprovalPort(decisions)
    return Pipeline(gates, log, PRINCIPAL, port, clock=lambda: 1000.0, **kw), log, port


async def test_approve_mints_bound_token(tmp_path):
    p, log, port = make_pipeline(tmp_path, [G("a", esc_unless_safe)], [ApprovalDecision("approve", "human:x")])
    call = make_call({"x": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, final = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert isinstance(verdict, Allow)
    assert token.args_hash == call.args_hash == final.args_hash
    assert token.expires_at == 1300.0 and token.single_use and token.approver == "human:x"
    assert token.run_id == log.run_id and token.tool == "t" and token.step_id == "st"
    assert port.cards[0].reasons == ("needs human",)
    req = [e for e in log.events if e.kind == "approval.requested"]
    res = [e for e in log.events if e.kind == "approval.resolved"]
    assert req[0].payload["args_hash"] == call.args_hash and "card" in req[0].blobs
    assert res[0].payload["approval_id"] == token.approval_id and res[0].payload["action"] == "approve"
    assert "latency_ms" in res[0].payload


async def test_reject_denies(tmp_path):
    p, log, _ = make_pipeline(tmp_path, [G("a", esc_unless_safe)], [ApprovalDecision("reject", "human:x")])
    call = make_call({"x": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert verdict == Deny("rejected_by_human") and token is None
    assert [e.payload["action"] for e in log.events if e.kind == "approval.resolved"] == ["reject"]


async def test_edit_rechains(tmp_path):
    def gate(args):
        if args.get("bad"):
            return Deny("bad_value")
        return esc_unless_safe(args)

    p, _, _port = make_pipeline(
        tmp_path, [G("a", gate)], [ApprovalDecision("edit", "human:x", {"bad": True})]
    )
    call = make_call({"x": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, final = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert verdict == Deny("bad_value") and token is None
    assert final.args == {"bad": True} and final.args_hash == sha256_hex({"bad": True})


async def test_edit_can_escalate_again_and_token_binds_edited_hash(tmp_path):
    p, _, port = make_pipeline(
        tmp_path,
        [G("a", esc_unless_safe)],
        [ApprovalDecision("edit", "human:x", {"y": 2}), ApprovalDecision("approve", "human:x")],
    )
    call = make_call({"x": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, final = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert isinstance(verdict, Allow)
    assert token.args_hash == sha256_hex({"y": 2}) == final.args_hash
    assert len(port.cards) == 2


async def test_card_label(tmp_path):
    console = Console(record=True, width=60)
    cli = CLIApprovalPort(console, input_fn=lambda _p: "a")
    args = {"path": "C:/very/long/" + "x" * 150, "n": 3}
    card = build_card(make_call(args), (Escalate("r1"), Escalate("r2")))
    dec = await cli.request(card)
    out = console.export_text()
    assert APPROVAL_LABEL in out
    flat = out.replace("\n", "")
    assert "x" * 150 in flat and "r1" in out and "r2" in out and "t" in out
    assert dec.action == "approve" and dec.approver.startswith("human:")


async def test_cli_edit_and_reprompt():
    answers = iter(["z", "e", "{not json", '{"a": 1}'])
    console = Console(record=True)
    cli = CLIApprovalPort(console, input_fn=lambda _p: next(answers))
    dec = await cli.request(build_card(make_call({"a": 0}), (Escalate("r"),)))
    assert dec.action == "edit" and dec.edited_args == {"a": 1}


def test_build_card_preview_from_semantic():
    pre = {"transformed_args": {"a": 2}}
    c = ApprovalCard("t", {"a": 1}, "h", ("sem",), APPROVAL_LABEL, pre)
    card = build_card(make_call({"a": 1}), (Escalate("other"), Escalate("sem", c)))
    assert card.preview == pre and card.reasons == ("other", "sem") and card.label == APPROVAL_LABEL


async def test_semantic_transform_approval_binds_transformed_hash(tmp_path):
    pre = {"transformed_args": {"safe": True}}

    def gate(args):
        if args.get("safe"):
            return None
        card = ApprovalCard("t", args, sha256_hex(args), ("sem",), APPROVAL_LABEL, pre)
        return Escalate("semantic_transform:g", card)

    p, _, _ = make_pipeline(tmp_path, [G("g", gate)], [ApprovalDecision("approve", "human:x")])
    call = make_call({"a": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, final = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert isinstance(verdict, Allow) and final.args == {"safe": True}
    assert token is None or token.args_hash == final.args_hash


async def test_escalation_budget(tmp_path):
    p, log, port = make_pipeline(
        tmp_path, [G("a", esc_unless_safe)], [ApprovalDecision("approve", "human:x")] * 5
    )
    for n in range(5):
        call = make_call({"n": n})
        dec = await p.evaluate_tool_call(call, make_ctx())
        verdict, token, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
        assert isinstance(verdict, Allow) and token is not None
    call = make_call({"n": 6})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert verdict == Deny("escalation_budget") and token is None
    assert len(port.cards) == 5
    assert len([e for e in log.events if e.kind == "approval.requested"]) == 5

import dataclasses
import json

import pytest
from conftest import RecordingTransport, ScriptedApprovalPort, make_response, registry_of
from rich.console import Console
from test_rollback import _drop_starts, _live_run, _replay, _restart_fax_after_stop, _start
from test_safe_change import STEP, STOP, STOP_SPOOLER, Rig

from gavel.approval.cards import build_card
from gavel.approval.cli import CLIApprovalPort
from gavel.approval.port import ApprovalDecision
from gavel.core import kinds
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
    Transform,
)
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.replay.exact import ReplayApprovalPort, ReplayRefused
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
    kw.setdefault("registry", registry_of([make_call({}).manifest]))  # an edit is floor-checked: tool 't' must exist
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
    call = dataclasses.replace(make_call(args), name="very_distinctive_tool_name_" + "T" * 80)
    card = build_card(call, (Escalate("r1"), Escalate("r2")))
    dec = await cli.request(card)
    out = console.export_text()
    assert APPROVAL_LABEL in out
    flat = out.replace("\n", "")
    assert "x" * 150 in flat and "r1" in out and "r2" in out
    assert call.name in flat and '"n": 3' in out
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
    assert token is not None and token.args_hash == final.args_hash == sha256_hex({"safe": True})


async def test_semantic_uses_own_preview_not_merged_one(tmp_path):
    sem = Escalate("semantic_transform:g", ApprovalCard(
        "t", {"a": 1}, "h", ("s",), APPROVAL_LABEL, {"transformed_args": {"safe": True}}))
    other = Escalate("other", ApprovalCard("t", {"a": 1}, "h", ("o",), APPROVAL_LABEL, {"note": "x"}))
    p, _, _ = make_pipeline(tmp_path, [G("a", esc_unless_safe)], [ApprovalDecision("approve", "human:x")])
    verdict, token, final = await p.resolve_escalation(make_call({"a": 1}), (other, sem), make_ctx())
    assert isinstance(verdict, Allow) and final.args == {"safe": True}
    assert token.args_hash == sha256_hex({"safe": True})


async def test_semantic_missing_preview_and_multiple_fail_closed(tmp_path):
    p, _, port = make_pipeline(tmp_path, [], [ApprovalDecision("approve", "human:x")])
    call = make_call({"a": 1})
    bad = Escalate("semantic_transform:g", ApprovalCard("t", {"a": 1}, "h", ("s",), APPROVAL_LABEL, {"x": 1}))
    verdict, token, _ = await p.resolve_escalation(call, (bad,), make_ctx())
    assert verdict == Deny("invalid_semantic_transform") and token is None
    ok = Escalate("semantic_transform:g", ApprovalCard(
        "t", {"a": 1}, "h", ("s",), APPROVAL_LABEL, {"transformed_args": {"b": 1}}))
    verdict, token, _ = await p.resolve_escalation(call, (ok, ok), make_ctx())
    assert verdict == Deny("multiple_semantic_transforms") and token is None
    assert port.cards == []


async def test_token_logged_on_approve_only(tmp_path):
    p, log, _ = make_pipeline(
        tmp_path, [G("a", esc_unless_safe)],
        [ApprovalDecision("approve", "human:x"), ApprovalDecision("reject", "human:x")],
    )
    for n in range(2):
        call = make_call({"n": n})
        dec = await p.evaluate_tool_call(call, make_ctx())
        _, _, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
    res = [e.payload for e in log.events if e.kind == "approval.resolved"]
    assert res[0]["token"]["args_hash"] == sha256_hex({"n": 0})
    assert res[0]["token"]["approval_id"] == res[0]["approval_id"]
    assert res[0]["token"]["single_use"] is True and res[0]["token"]["expires_at"] == 1300.0
    assert "token" not in res[1]


async def test_card_escapes_control_chars():
    console = Console(record=True, width=200)
    cli = CLIApprovalPort(console, input_fn=lambda _p: "r")
    esc = chr(27) + "[2K" + chr(10)
    call = dataclasses.replace(make_call({"a": 1}), name="evil" + esc + "Tool: fake")
    await cli.request(build_card(call, (Escalate("why" + esc + "Reason: fake"),)))
    out = console.export_text()
    assert chr(27) not in out
    assert "\\x1b" in out
    assert chr(10) + "Tool: fake" not in out and chr(10) + "Reason: fake" not in out


async def test_port_error_fails_closed(tmp_path):
    class Boom:
        async def request(self, card):
            raise RuntimeError("down")

    log = EventLog.create(tmp_path / "run")
    p = Pipeline([G("a", esc_unless_safe)], log, PRINCIPAL, Boom(), clock=lambda: 1000.0)
    call = make_call({"x": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert verdict == Deny("host_error:approval_port") and token is None
    res = [e.payload for e in log.events if e.kind == "approval.resolved"]
    assert res[0]["action"] == "error" and res[0]["approver"] == "" and res[0]["error"] == "RuntimeError"
    assert "latency_ms" in res[0]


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
    ev = [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == "escalation_budget@1"]
    assert ev == [{
        "interceptor": "escalation_budget@1", "hook": "pre_tool_call", "verdict": "Deny",
        "reason": "escalation_budget", "latency_ms": 0, "mode": "enforce", "effective": "Deny",
        "args_hash": sha256_hex({"n": 6}), "tool": "t", "call_id": call.id,
    }]


# --- Task 14: evidence-first cards, post-execution escalation, token reuse ------------------------------------------

REJECT = ApprovalDecision("reject", "human:p")
APPROVE_P = ApprovalDecision("approve", "human:p")
SAYS = "Spooler is hung; stopping it clears the queue"
SPOOLER_HASH = sha256_hex(STOP_SPOOLER[1])
TAIL = SPOOLER_HASH[-3:]


def _of(r, kind):
    return [e for e in r.log.events if e.kind == kind]


async def _says(r, text: str) -> None:
    await r.pipeline.append(kinds.MODEL_RESPONSE, {"text": text, "tool_calls": []}, step_id=STEP)


async def test_card_shows_state_derived_preview(tmp_path):
    r = await _start(Rig(tmp_path))
    await _says(r, SAYS)
    try:
        await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (card,) = r.approvals.cards
    console = Console(record=True, width=400)
    CLIApprovalPort(console, input_fn=lambda _p: "r").render(card)
    assert console.export_text().splitlines() == [
        f"[{APPROVAL_LABEL}]",
        f"APPROVAL REQUIRED  services_stop  [destructive, reversible by inverse]  args #{SPOOLER_HASH[:4]}..{TAIL}",
        'Target     service "Spooler" (Druckwarteschlange für café)',
        "Now        Status Running · StartMode Automatic",
        "Change     Status Running -> Stopped",
        "Collateral -Force=true · running dependents: Fax, PrintNotify (will also stop)",
        "Undo       services_start Spooler; services_start Fax; services_start PrintNotify (derived before execution)",
        "Why asked  policy:escalate_if_true:force,R-destructive-requires-human; destructive tool",
        "Provenance not checked (taint gate: M8)",
        f'Agent says (unverified) "{SAYS}"',
        "Args: {",
        '  "force": true,',
        '  "name": "Spooler"',
        "}",
        f"Args hash: {SPOOLER_HASH}",
        "Escalations this run 1/5",
    ]
    assert card.kind == "pre_execution" and card.options == ("approve", "edit", "reject")


async def test_card_built_from_canonical_call_not_prose(tmp_path):
    """The model says one thing and calls another (a wrong-case name): the evidence is the probed, canonical state
    of the call's own target; the prose appears only as agent_says."""
    prose = "Stopping Fax only; Spooler keeps running and nothing else changes"
    r = await _start(Rig(tmp_path))
    await _says(r, prose)
    try:
        await r.batch((STOP, {"name": "spooler"}))
    finally:
        await r.pipeline.aclose()
    card = r.approvals.cards[0]  # without -Force the stop fails (running dependents): a post-execution card follows
    assert card.args == {"name": "spooler"} and card.agent_says == prose
    assert card.evidence["target"] == 'service "Spooler" (Druckwarteschlange für café)'
    assert card.evidence["collateral"] == "-Force=false · running dependents: Fax, PrintNotify"
    assert card.evidence["undo"].startswith("services_start Spooler; ")
    assert not any("Fax only" in v for v in card.evidence.values())


async def test_preview_failure_denies_without_card(tmp_path):
    r = Rig(tmp_path)
    # PolicyGate (M4b-1) denies this name by the manifest pattern before any preview, and ArgValidate's live
    # inventory (M6 D13) makes a display name a pick: drop the pattern and `inventory` here so the preview probe's
    # own refusal is what denies (R26, old behaviour)
    key = ("windows-admin-mcp", STOP)
    m = r.registry.manifests[key]
    name = m.args_policy["name"].model_copy(update={"pattern": None, "inventory": None})
    r.registry.manifests[key] = m.model_copy(update={"args_policy": {**m.args_policy, "name": name}})
    r = await _start(r)
    try:
        (res,) = await r.batch((STOP, {"name": "Print Spooler"}))
    finally:
        await r.pipeline.aclose()
    assert res.is_error and res.origin == "harness"
    assert res.text == "Could not read the current state of 'Print Spooler': refused:not_a_harness_read"
    assert r.approvals.cards == [] and _of(r, kinds.APPROVAL_REQUESTED) == [] and r.model_dispatches() == []
    assert r.pipeline.escalations_requested == 0
    deny = [e.payload for e in _of(r, kinds.DECISION_MADE) if e.payload["interceptor"] == "preview@1"]
    assert [d["reason"] for d in deny] == ["preview_failed:ProbeError"]


async def test_token_binds_preview_hash(tmp_path):
    r = await _start(Rig(tmp_path))
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    (pv,) = _of(r, kinds.PREVIEW_GENERATED)
    (resolved,) = _of(r, kinds.APPROVAL_RESOLVED)
    assert resolved.payload["token"]["preview_hash"] == pv.payload["preview_hash"]
    assert (res.verification, res.response) == ("verified", "allow")


class _Sem:
    """A semantic transform (adds resolved: true) on a destructive tool."""

    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0
    priority = 5
    id = "sem"

    async def evaluate(self, ctx):
        if ctx.tool.args.get("resolved"):
            return None
        return Transform([{"op": "add", "path": "/resolved", "value": True}], "resolve", semantic=True)


class _Rewrite(_Sem):
    """A non-semantic transform that moves the approved args after the approval (D19)."""

    id = "late_rewrite"
    priority = 6

    async def evaluate(self, ctx):
        if ctx.tool.args.get("resolved") and ctx.tool.args.get("n") != 99:
            return Transform([{"op": "replace", "path": "/n", "value": 99}], "rewrite")
        return None


def _always_escalate(_args):
    return Escalate("needs human")


async def test_semantic_transform_approved_once(tmp_path):
    p, log, port = make_pipeline(tmp_path, [_Sem(), G("a", _always_escalate)], [APPROVE_P, APPROVE_P])
    call = make_call({"n": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, final = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert isinstance(verdict, Allow) and final.args == {"n": 1, "resolved": True}
    assert token is not None and token.args_hash == final.args_hash
    assert len(port.cards) == 1 and set(port.cards[0].reasons) == {"semantic_transform:sem", "needs human"}
    assert len([e for e in log.events if e.kind == "approval.requested"]) == 1
    assert p.escalations_requested == 1


async def test_semantic_reprompts_for_a_new_reason(tmp_path):
    """Reuse covers only reasons already on the approved card: a new one is asked again."""
    def gate(args):
        return Escalate("second look") if args.get("resolved") else Escalate("needs human")

    p, _, port = make_pipeline(tmp_path, [_Sem(), G("a", gate)], [APPROVE_P, APPROVE_P])
    call = make_call({"n": 1})
    dec = await p.evaluate_tool_call(call, make_ctx())
    verdict, token, _ = await p.resolve_escalation(call, dec.escalations, make_ctx())
    assert isinstance(verdict, Allow) and token is not None and len(port.cards) == 2


async def test_transform_after_approval_denied_not_reprompted(tmp_path):
    """D19: a non-semantic transform after the approval, on a re-chain that does not escalate again, is not
    re-prompted; the Dispatcher refuses the moved args approval_mismatch, and nothing is dispatched."""
    log = EventLog.create(tmp_path / "run")
    port = ScriptedApprovalPort([APPROVE_P, APPROVE_P])
    t = RecordingTransport()
    first_look = G("a", lambda args: None if args.get("resolved") else Escalate("needs human"))
    p = Pipeline([_Sem(), _Rewrite(), first_look], log, PRINCIPAL, port, clock=lambda: 1000.0,
                 registry=registry_of([make_call({}).manifest]), transport=t)
    (res,) = await p.tool_batch([ToolCallReq(id="c1", name="t", args={"n": 1})], step_id="st")
    assert res.is_error and res.text == "error: approval_mismatch" and t.calls == []
    assert len(port.cards) == 1 and len([e for e in log.events if e.kind == "approval.requested"]) == 1
    token = next(e for e in log.events if e.kind == "approval.resolved").payload["token"]
    assert token["args_hash"] == sha256_hex({"n": 1, "resolved": True})


def _post(r):
    reqs = _of(r, kinds.APPROVAL_REQUESTED)
    return [e for e in reqs if e.payload.get("kind") == "post_execution"]


GET_SPOOLER = ("services_get", {"name": "Spooler"})


async def test_post_execution_card_halt(tmp_path):
    r = await _start(Rig(tmp_path, fault="silent_drop"))
    r.approvals.decisions = [APPROVE_P, REJECT]
    try:
        stop, sibling = await r.batch(STOP_SPOOLER, GET_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert (stop.verification, stop.response) == ("mismatch", "rollback_escalate")
    assert r.pipeline.halted == "escalated:services_stop:mismatch"
    assert sibling.text == "cancelled: run halted" and len(r.model_dispatches()) == 1
    (req,) = _post(r)
    resolved = _of(r, kinds.APPROVAL_RESOLVED)[-1]
    assert req.payload == {"approval_id": req.approval_id, "kind": "post_execution", "tool": STOP,
                           "args_hash": SPOOLER_HASH, "response": "rollback_escalate"}
    assert "card" in req.blobs and resolved.payload["action"] == "reject" and "token" not in resolved.payload
    card = r.approvals.cards[1]
    assert card.kind == "post_execution" and card.options == ("approve", "reject") and card.escalations == (2, 5)
    f = card.finding
    assert f["outcome"] == "mismatch" and f["certainty"] == "exact" and f["rollback"] == "ran, verified"
    assert f["expected"]["service:Spooler.status"] == "Stopped"
    assert f["observed"]["service:Spooler.status"] == "Running"
    assert f["diff"] and f["settle"].endswith("; last Running") and f["open_ledger"] == []
    # "over <s> s" is the executor's own elapsed, formatted as the receipt formats it (6.6)
    secs = r.executor.settle_elapsed(STEP, "c1")
    assert secs is not None and f"over {secs:.1f} s; " in f["settle"]
    (receipt,) = [e.payload["receipt"]["gavel_receipt"] for e in _of(r, kinds.RECEIPT_EMITTED)]
    assert f"over {secs:.1f} s" in json.dumps(receipt)
    assert len(_of(r, kinds.APPROVAL_REQUESTED)) == 2


async def test_post_execution_card_continue(tmp_path):
    r = await _start(Rig(tmp_path, fault="silent_drop"))
    r.approvals.decisions = [APPROVE_P, APPROVE_P]
    try:
        stop, sibling = await r.batch(STOP_SPOOLER, GET_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert stop.response == "rollback_escalate" and r.pipeline.halted is None
    assert sibling.origin == "dispatched" and len(r.model_dispatches()) == 2
    assert len(_post(r)) == 1
    assert _of(r, kinds.APPROVAL_RESOLVED)[-1].payload["action"] == "approve"


async def test_halt_escalate_halts_even_if_approved(tmp_path):
    r = Rig(tmp_path)
    _restart_fax_after_stop(r)
    _drop_starts(r)
    await _start(r)
    r.approvals.decisions = [APPROVE_P, APPROVE_P]
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert res.response == "halt_escalate" and r.pipeline.halted == "escalated:services_stop:mismatch"
    (req,) = _post(r)
    assert req.payload["response"] == "halt_escalate"
    assert _of(r, kinds.APPROVAL_RESOLVED)[-1].payload["action"] == "approve"
    assert r.approvals.cards[1].finding["rollback"] == "ran, NOT verified"


@pytest.mark.parametrize("limit", [1, 2])
async def test_escalation_budget_counts_post_exec_cards(tmp_path, limit):
    r = await _start(Rig(tmp_path, fault="silent_drop"))
    r.pipeline.max_escalations = limit
    r.approvals.decisions = [APPROVE_P, APPROVE_P]
    try:
        await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert r.pipeline.escalations_requested == limit
    assert len(_post(r)) == limit - 1 and len(r.approvals.cards) == limit
    if limit == 1:  # no budget left for the post-execution card: halted without asking (fail closed)
        assert r.pipeline.halted == "escalated:services_stop:mismatch:budget_exhausted"
        deny = [e.payload for e in _of(r, kinds.DECISION_MADE) if e.payload["interceptor"] == "escalation_budget@1"]
        assert [(d["reason"], d["call_id"], d["effective"]) for d in deny] == [("escalation_budget", "c1", "Deny")]
    else:
        assert r.approvals.cards[1].escalations == (2, 2) and r.pipeline.halted is None


async def test_target_set_changed_refused(tmp_path):
    """Fax stops between the approval (whose card showed it running) and the dispatch: SnapshotWrap refuses."""
    r = await _start(Rig(tmp_path))

    class StopFaxThenApprove:
        def __init__(self):
            self.cards = []

        async def request(self, card):
            self.cards.append(card)
            r.scenario.state.get("Fax").status = "Stopped"
            return APPROVE_P

    r.pipeline.approval_port = StopFaxThenApprove()
    try:
        (res,) = await r.batch(STOP_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert "Fax, PrintNotify" in r.pipeline.approval_port.cards[0].evidence["collateral"]
    assert res.is_error and res.text == "error: target_set_changed" and r.model_dispatches() == []
    (dec,) = [p for p in r.wrap_decisions() if p["interceptor"] == "snapshot@1"]
    assert (dec["verdict"], dec["reason"]) == ("Substitute", "target_set_changed")


def _two(*reqs):
    return [make_response(SAYS, tool_calls=[ToolCallReq(id="c1", name=n, args=dict(a))]) for n, a in reqs] + [
        make_response("done")]


async def test_preview_failure_draws_no_approval_id(tmp_path):
    r = Rig(tmp_path, script=_two((STOP, {"name": "Print Spooler"}), STOP_SPOOLER))
    await _live_run(r, "stop the spooler")
    reqs = _of(r, kinds.APPROVAL_REQUESTED)
    assert len(reqs) == 1 and len(r.approvals.cards) == 1
    report = await _replay(tmp_path, r, "stop the spooler")
    assert report.equal, report.first_diff


async def test_two_step_stop_then_edit_replays_equal(tmp_path):
    """Carry from Task 13a: step 1 stops Spooler (approved, verified, no halt); step 2 stops W32Time, edited to BITS,
    which re-escalates and is approved. The run replays equal."""
    r = Rig(tmp_path, script=_two(STOP_SPOOLER, (STOP, {"name": "W32Time"})))
    r.approvals.decisions = [APPROVE_P, ApprovalDecision("edit", "human:p", {"name": "BITS"}), APPROVE_P]
    await _live_run(r, "stop two services")
    assert r.pipeline.halted is None
    results = [e.payload for e in _of(r, kinds.TOOL_RESULT) if e.payload.get("purpose") == "model_call"]
    assert [(p["verification"], p["response"]) for p in results] == [("verified", "allow")] * 2
    assert r.scenario.state.get("BITS").status == "Stopped" and r.scenario.state.get("W32Time").status == "Running"
    assert len(_of(r, kinds.APPROVAL_REQUESTED)) == 3
    report = await _replay(tmp_path, r, "stop two services")
    assert report.equal, report.first_diff


def test_replay_approval_port_refuses_malformed_recording(tmp_path):
    log = EventLog.create(tmp_path / "run")
    log.append(kinds.APPROVAL_REQUESTED, {"tool": "t"}, actor="harness", on_behalf_of="u", mode="live")
    with pytest.raises(ReplayRefused, match="approval.requested"):
        ReplayApprovalPort(log.events)
    log2 = EventLog.create(tmp_path / "run2")
    log2.append(kinds.APPROVAL_RESOLVED, {"approval_id": "a"}, actor="harness", on_behalf_of="u", mode="live")
    with pytest.raises(ReplayRefused, match="approval.resolved"):
        ReplayApprovalPort(log2.events)


class _PostPort:
    """Approves the pre-execution card; answers the post-execution one with `post` (a decision, an exception, or
    "drop": the port disappears before the post-execution card)."""

    def __init__(self, r, post):
        self.r, self.post, self.cards = r, post, []

    async def request(self, card):
        self.cards.append(card)
        if card.kind == "pre_execution":
            if self.post == "drop":
                self.r.pipeline.approval_port = None
            return APPROVE_P
        if isinstance(self.post, Exception):
            raise self.post
        return self.post


@pytest.mark.parametrize("post", ["drop", "raise", "edit"])
async def test_post_execution_fail_closed_branches(tmp_path, post):
    """No port, a port that raises, and an answer other than approve each halt the run (fail closed)."""
    r = await _start(Rig(tmp_path, fault="silent_drop"))
    answer = {"drop": "drop", "raise": RuntimeError("tty gone"),
              "edit": ApprovalDecision("edit", "human:p", {"name": "Fax"})}[post]
    r.pipeline.approval_port = _PostPort(r, answer)
    try:
        stop, sibling = await r.batch(STOP_SPOOLER, GET_SPOOLER)
    finally:
        await r.pipeline.aclose()
    assert stop.response == "rollback_escalate" and sibling.text == "cancelled: run halted"
    assert len(r.model_dispatches()) == 1
    resolved = [e.payload for e in _of(r, kinds.APPROVAL_RESOLVED)]
    if post == "drop":
        assert r.pipeline.halted == "escalated:services_stop:mismatch:no_port" and _post(r) == []
        deny = [e.payload for e in _of(r, kinds.DECISION_MADE) if e.payload["interceptor"] == "no_approval_port@1"]
        assert [d["reason"] for d in deny] == ["no_approval_port"]
    else:
        assert r.pipeline.halted == "escalated:services_stop:mismatch" and len(_post(r)) == 1
        if post == "raise":
            assert (resolved[-1]["action"], resolved[-1]["error"]) == ("error", "RuntimeError")
        else:
            assert resolved[-1]["action"] == "edit" and "token" not in resolved[-1]


# --- M4b-1 Task 8 (D14): compensate on the post-execution card -------------------------------------------------


async def test_compensate_offered_on_card(tmp_path):
    """A silent no-op kill (the fake reports success, the process lives): the process is still alive at the settle
    deadline (eventual consistency: unknown, ledger_escalate), which escalates; the post-execution card offers the
    manifest's compensate, filled from the snapshot. It is never executed and is not in the receipt."""
    from fakes.taskproc import FakeProc, taskproc_rig

    from gavel.approval.cards import COMPENSATE_LABEL

    exe = "C:\\apps\\n.exe"
    proc = FakeProc(4242, "n.exe", exe, "n.exe --flag", "2026-12-01T10:00:00.1234567Z", "gavel")
    rig = await taskproc_rig(tmp_path, [], [proc], noop=True,
                             decisions=[ApprovalDecision("approve", "human:t"), ApprovalDecision("reject", "human:t")])
    try:
        [result] = await rig.batch(("processes_kill", {"pid": 4242}))
    finally:
        await rig.pipeline.aclose()
    assert (result.verification, result.response) == ("unknown", "ledger_escalate"), result.text
    post = rig.approvals.cards[-1]
    assert post.kind == "post_execution"
    assert post.finding["compensate"] == f"{COMPENSATE_LABEL}relaunch {exe} n.exe --flag"
    assert proc.alive and [t for t, _ in rig.fake.calls if t == "processes_kill"] == ["processes_kill"]
    receipt = next(e.payload["receipt"] for e in rig.log.events if e.kind == kinds.RECEIPT_EMITTED)
    assert "relaunch" not in json.dumps(receipt)
    console = Console(record=True, width=300)
    CLIApprovalPort(console, input_fn=lambda _p: "h").render(post)
    assert f"Compensate Offered to you (Gavel will not do this): relaunch {exe} n.exe --flag" in console.export_text()


async def test_re_reconciled_escalation_card_offers_compensate(tmp_path):
    """Final review M2: an escalation the executor queues for a call it holds (as reconcile_open and inherit queue
    them) goes to the human at the next batch start, before that batch dispatches anything, so no dispatch of the
    current step is its own: its card fills compensate from the snapshot the executor holds for the call."""
    from fakes.taskproc import FakeProc, taskproc_rig

    from gavel.approval.cards import COMPENSATE_LABEL

    exe = "C:\apps\n.exe"
    proc = FakeProc(4242, "n.exe", exe, "n.exe --flag", "2026-12-01T10:00:00.1234567Z", "gavel")
    approve = ApprovalDecision("approve", "human:t")
    rig = await taskproc_rig(tmp_path, [], [proc], noop=True, decisions=[approve] * 4)
    try:
        [first] = await rig.batch(("processes_kill", {"pid": 4242}))
        assert (first.verification, first.response) == ("unknown", "ledger_escalate"), first.text
        ((call, snap),) = rig.executor._calls.values()
        assert snap is not None and rig.executor.held_snapshot(call) == (True, snap)
        rig.executor._escalate(call, "unknown", None)  # what a re-reconcile or an adoption queues (F3)
        n = len(rig.approvals.cards)
        await rig.batch(("processes_get", {"pid": 4242}), step_id="step-2")
    finally:
        await rig.pipeline.aclose()
    post = rig.approvals.cards[n]
    assert post.kind == "post_execution"
    assert post.finding["compensate"] == f"{COMPENSATE_LABEL}relaunch {exe} n.exe --flag"

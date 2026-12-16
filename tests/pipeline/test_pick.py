"""The human pick (M6 Task 14, D13, F2; Review Focus 2) over an in-process WinSim.

A write whose target is not exactly a service never has its arguments transformed: it escalates to a pick card
that stops the chain, carries no preview and accepts only edit or reject. The edit re-runs the floor and the whole
chain, so the change itself is approved on a second card bound to the picked target's args_hash.
"""

from __future__ import annotations

from fakes.inventory import InventoryRig
from rich.console import Console

from gavel.approval.cards import build_card, pick_field
from gavel.approval.cli import CLIApprovalPort
from gavel.approval.port import ApprovalDecision
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import PICK_PREFIXES, ApprovalCard, Escalate, Hook, Kind

PICK_NAME = "pick_target:name"  # card.reasons keep the code (R28); the sentence is display only
ARG = "arg_validate@2"
REJECT = ApprovalDecision("reject", "human:x")
APPROVE = ApprovalDecision("approve", "human:x")
LATER_GATES = ("policy_gate@", "target_resolve@", "approval_gate@", "ledger@")


def _later_gate_decisions(r: InventoryRig) -> list[dict]:
    return [e.payload for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"].startswith(LATER_GATES)]


def test_pick_prefixes():
    assert PICK_PREFIXES == ("pick_target:", "clarify:")


async def test_spoolerx_stop_escalates_with_candidates_never_transforms(tmp_path):
    """Review Focus 2, on WinSim: no preview call, no args.transformed event; card.candidates lists Spooler with its
    status; reason pick_target:name."""
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    [res] = await r.batch(("services_stop", {"name": "SpoolerX"}))
    [d] = r.decisions(ARG)
    assert (d["verdict"], d["reason"]) == ("Escalate", "pick_target:name")
    assert d["finding"]["field"] == "name" and d["finding"]["candidates"] == ["Spooler"]
    assert r.events(kinds.ARGS_TRANSFORMED) == [] and r.events(kinds.PREVIEW_GENERATED) == []
    probes = [e.payload["tool"] for e in r.dispatched("harness_read")]
    assert probes == ["config_get", "sim_probe_host_info", "sim_probe_svc_inventory"]  # no preview probe
    [card] = r.port.cards
    assert card.reasons == (PICK_NAME,) and card.args == {"name": "SpoolerX"}
    assert card.candidates == ({"name": "Spooler", "display_name": "Print Spooler", "status": "Running"},)
    assert card.options == ("edit", "reject") and card.preview is None and card.evidence is None
    assert res.is_error and r.dispatched("model_call") == []


async def test_display_name_with_space_on_write_escalates(tmp_path):
    """services_stop{"name": "Print Spooler"}: a pick card, not PolicyGate's arg_pattern deny."""
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    await r.batch(("services_stop", {"name": "Print Spooler"}))
    assert [(d["verdict"], d["reason"]) for d in r.decisions(ARG)] == [("Escalate", "pick_target:name")]
    assert _later_gate_decisions(r) == []
    [card] = r.port.cards
    assert card.reasons == (PICK_NAME,) and card.candidates[0]["name"] == "Spooler"
    assert r.events(kinds.ARGS_TRANSFORMED) == []  # a write's target is never transformed (R27 minor 3)
    [requested] = r.events(kinds.APPROVAL_REQUESTED)  # the audit record keeps the code, not display text (R28)
    assert r.log.blobs.get_json(requested.blobs["card"])["reasons"] == ["pick_target:name"]


async def test_pick_stops_chain_no_policy_or_approval_gate(tmp_path):
    """F2: no decision.made from policy_gate, target_resolve or approval_gate for the unrepaired args; the card's
    reasons are only pick_target:name."""
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    await r.batch(("services_stop", {"name": "SpoolerX"}))
    assert _later_gate_decisions(r) == []
    [card] = r.port.cards
    assert card.reasons == (PICK_NAME,)
    [resolved] = r.events(kinds.APPROVAL_RESOLVED)
    assert resolved.payload["action"] == "reject"


async def test_approve_on_pick_card_refused(tmp_path):
    """F2: ScriptedApprovalPort answers approve -> Deny invalid_pick_decision; no token minted; nothing dispatched."""
    r = InventoryRig(tmp_path, decisions=[APPROVE])
    await r.start()
    [res] = await r.batch(("services_stop", {"name": "SpoolerX"}))
    [resolved] = r.events(kinds.APPROVAL_RESOLVED)
    assert resolved.payload["action"] == "approve" and "token" not in resolved.payload
    refusals = [d for d in r.events(kinds.DECISION_MADE) if d.payload["reason"] == "invalid_pick_decision"]
    assert len(refusals) == 1 and refusals[0].seq > resolved.seq
    assert res.is_error and r.dispatched("model_call") == [] and len(r.port.cards) == 1


async def test_pick_rechains_and_binds_picked_args_hash(tmp_path):
    """ScriptedApprovalPort edits to {"name": "Spooler"}; floor and chain re-run; second card from approval_gate;
    token args_hash == sha256_hex({"name": "Spooler"})."""
    picked = {"name": "Spooler"}
    r = InventoryRig(tmp_path, decisions=[ApprovalDecision("edit", "human:x", picked), APPROVE])
    await r.start()
    [res] = await r.batch(("services_stop", {"name": "SpoolerX"}))
    assert [d["verdict"] for d in r.decisions(ARG)] == ["Escalate", "Abstain"]  # the chain ran again on the pick
    first, second = r.port.cards
    assert first.reasons == (PICK_NAME,) and second.args == picked and second.candidates == ()
    assert not any(x.startswith(PICK_PREFIXES) for x in second.reasons) and second.evidence is not None
    assert second.options == ("approve", "edit", "reject")
    tokens = [e.payload["token"] for e in r.events(kinds.APPROVAL_RESOLVED) if "token" in e.payload]
    assert [t["args_hash"] for t in tokens] == [sha256_hex(picked)]
    [d] = r.dispatched("model_call")
    assert d.payload["args_hash"] == sha256_hex(picked) and not res.is_error
    assert r.scenario.state.get("Spooler").status == "Stopped"  # WinSim only


async def test_pick_of_critical_service_denied_on_rechain(tmp_path):
    """F2: a pick of a protected service is denied on the re-chain, with no second card."""
    r = InventoryRig(tmp_path, decisions=[ApprovalDecision("edit", "human:x", {"name": "EventLog"})])
    await r.start()
    [res] = await r.batch(("services_stop", {"name": "EventLogX"}))
    [card] = r.port.cards
    assert card.reasons == (PICK_NAME,) and card.candidates[0]["name"] == "EventLog"
    assert res.is_error and "protected" in res.text and r.dispatched("model_call") == []
    assert r.scenario.state.get("EventLog").status == "Running"


async def test_pick_list_escaped():
    """F21: the CLI's numbered list passes each name through escape_text; no "a" option; a number edits the
    argument to that candidate's name."""
    rows = ({"name": "Spooler", "display_name": "Print \u202eSpooler", "status": "Running"},
            {"name": "Spool\x1b[31mer", "display_name": "Evil", "status": "Stopped"})
    stub = ApprovalCard("services_stop", {"name": "SpoolerX"}, sha256_hex({"name": "SpoolerX"}), ("pick_target:name",),
                        "label", candidates=rows)
    from gavel.intercept.contract import ToolCall
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    m = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", "services_stop")]
    call = ToolCall("c1", m.server, "services_stop", {"name": "SpoolerX"}, sha256_hex({"name": "SpoolerX"}), m)
    card = build_card(call, (Escalate("pick_target:name", stub),))
    assert card.candidates == rows and card.options == ("edit", "reject")
    prompts: list[str] = []
    answers = iter(["a", "9", "2"])

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    console = Console(record=True, width=200)
    dec = await CLIApprovalPort(console, input_fn=answer).request(card)
    out = console.export_text()
    assert "\u202e" not in out and "\x1b" not in out
    assert "1. Spooler (Print \\u202eSpooler, Running)" in out and "2. Spool\\x1b[31mer (Evil, Stopped)" in out
    assert all("[a]pprove" not in p for p in prompts) and len(prompts) == 3
    # R28: the field comes from the card's pick_target:name code; the sentence is shown, the code is kept
    assert card.reasons == ("pick_target:name",) and pick_field(card) == "name"
    assert "Pick the target for 'name':" in out and "'name' does not name exactly one service: pick the target." in out
    assert dec.action == "edit" and dec.edited_args == {"name": "Spool\x1b[31mer"}


def test_pick_reason_display_and_field_from_code():
    """R27 minor 1, R28: a pick code is shown in plain words at display time only; the field comes from the code."""
    from gavel.approval.cards import pick_field, reason_display

    assert reason_display("pick_target:name") == "'name' does not name exactly one service: pick the target."
    assert reason_display("clarify:taskPath") == "'taskPath' is ambiguous: clarify the target."
    assert reason_display("destructive tool") == "destructive tool"
    card = ApprovalCard("t", {}, "h", ("destructive tool", "clarify:taskPath"), "label")
    assert pick_field(card) == "taskPath" and pick_field(ApprovalCard("t", {}, "h", ("x",), "label")) is None
    shown = ApprovalCard("t", {}, "h", (reason_display("pick_target:display"),), "label")
    assert pick_field(shown) is None  # display text is never parsed back into control data


class _EarlyEscalate:
    """An Escalate that is not a pick, before ArgValidate's priority (30), so one chain holds both kinds."""

    id = "early_escalate"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    priority = 10
    on_error = "deny"
    timeout_s = 5.0

    async def evaluate(self, ctx):
        return Escalate("needs a second look")


async def test_pick_mixed_with_other_escalation_fails_closed(tmp_path):
    """R27 minor 3: a pick plus a non-pick Escalate in one chain is not all picks, so the preview runs; the preview of
    the unrepaired target fails and the call is denied preview_failed: no card, nothing dispatched."""
    r = InventoryRig(tmp_path, decisions=[APPROVE], edit=lambda items: [*items, _EarlyEscalate()])
    await r.start()
    [res] = await r.batch(("services_stop", {"name": "SpoolerX"}))
    assert [(d["verdict"], d["reason"]) for d in r.decisions(ARG)] == [("Escalate", "pick_target:name")]
    deny = [e.payload["reason"] for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == "preview@1"]
    assert len(deny) == 1 and deny[0].startswith("preview_failed")
    assert res.is_error and r.port.cards == [] and r.events(kinds.APPROVAL_REQUESTED) == []
    assert r.dispatched("model_call") == [] and r.events(kinds.ARGS_TRANSFORMED) == []
    assert r.scenario.state.get("Spooler").status == "Running"


def _pick_card(reasons: tuple[str, ...], args: dict) -> ApprovalCard:
    rows = ({"name": "Spooler", "display_name": "Print Spooler", "status": "Running"},)
    return ApprovalCard("services_stop", args, sha256_hex(args), reasons, "label", options=("edit", "reject"),
                        candidates=rows)


async def test_cli_pick_writes_the_coded_field_not_name():
    """R28: a pick on a field other than name (synthetic pick_target:display) edits that field; name is untouched."""
    card = _pick_card(("pick_target:display",), {"name": "keep", "display": "Spooler X"})
    console = Console(record=True, width=200)
    dec = await CLIApprovalPort(console, input_fn=lambda prompt: "1").request(card)
    assert "Pick the target for 'display':" in console.export_text()
    assert dec.action == "edit" and dec.edited_args == {"name": "keep", "display": "Spooler"}


async def test_cli_pick_card_without_code_offers_no_edit():
    """R28: a card offering only edit/reject but carrying no pick code names no field: no silent "name" fallback; the
    CLI says so and accepts only reject."""
    card = _pick_card((PICK_TEXT_NAME,), {"name": "SpoolerX"})  # display text, not a code
    prompts: list[str] = []
    answers = iter(["1", "e", "r"])

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    console = Console(record=True, width=200)
    dec = await CLIApprovalPort(console, input_fn=answer).request(card)
    assert dec.action == "reject" and dec.edited_args is None and len(prompts) == 3
    assert all(p == "[r]eject: " for p in prompts) and "Gavel will not offer an edit" in console.export_text()


PICK_TEXT_NAME = "'name' does not name exactly one service: pick the target."

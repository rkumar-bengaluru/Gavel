"""CLIApprovalPort: evidence-first and escalation cards, escaping, and an interruptible prompt (Task 14, design 6.2,
9.6)."""

from __future__ import annotations

import asyncio
import threading
import time

from rich.console import Console

from gavel.approval.cli import CLIApprovalPort
from gavel.core.canon import sha256_hex
from gavel.intercept.contract import APPROVAL_LABEL, ApprovalCard

EVIDENCE = {
    "target": 'service "Spooler" (Druckwarteschlange für café)',
    "now": "Status Running · StartMode Automatic",
    "change": "Status Running -> Stopped",
    "collateral": "-Force=false · running dependents: none",
    "undo": "services_start Spooler (derived before execution)",
    "provenance": "not checked (taint gate: M8)",
}


def _card(args: dict, **kw) -> ApprovalCard:
    base = {
        "tool": "services_stop", "args": args, "args_hash": sha256_hex(args), "reasons": ("destructive tool",),
        "label": APPROVAL_LABEL, "risk": "destructive", "reversibility": "inverse_op", "evidence": dict(EVIDENCE),
        "escalations": (1, 5),
    }
    return ApprovalCard(**(base | kw))


def _render(card: ApprovalCard) -> list[str]:
    console = Console(record=True, width=400)
    CLIApprovalPort(console, input_fn=lambda _p: "r").render(card)
    return console.export_text().splitlines()


def test_card_escapes_bidi_and_c1_in_args_and_agent_says():
    evil = "a\u202eb\x9bc"
    lines = _render(_card({"name": evil}, agent_says="trust me " + evil, reasons=("why" + evil,)))
    out = "\n".join(lines)
    assert "\u202e" not in out and "\x9b" not in out
    assert '"name": "a\\u202eb\\x9bc"' in out  # Args: json.dumps, then escape(c0=False)
    assert 'Agent says (unverified) "trust me a\\u202eb\\x9bc"' in lines
    assert "Why asked  whya\\u202eb\\x9bc" in lines


def test_card_non_ascii_display_name_kept():
    lines = _render(_card({"name": "Spooler", "note": "für café"}))
    assert 'Target     service "Spooler" (Druckwarteschlange für café)' in lines
    assert '  "note": "für café"' in lines  # ensure_ascii=False: printable non-ASCII is never escaped
    assert "Now        Status Running · StartMode Automatic" in lines


def test_card_header_and_no_agent_line_without_prose():
    args = {"name": "Spooler"}
    h = sha256_hex(args)
    lines = _render(_card(args, reversibility="irreversible"))
    assert lines[1] == f"APPROVAL REQUIRED  services_stop  [destructive, irreversible]  args #{h[:4]}..{h[-3:]}"
    assert not any(line.startswith("Agent says") for line in lines)
    assert lines[-1] == "Escalations this run 1/5"


def _post_card() -> ApprovalCard:
    args = {"name": "Spooler", "force": True}
    finding = {
        "outcome": "mismatch", "certainty": "exact", "response": "rollback_escalate",
        "expected": {"service:Spooler.status": "Stopped"}, "observed": {"service:Spooler.status": "Running"},
        "diff": [{"path": "service:Spooler.status", "expected": "Stopped", "observed": "Running"}],
        "settle": "3 polls over 41 s; last Running", "rollback": "ran, verified",
        "open_ledger": [{"tool": "services_stop", "target": "Fax", "state": "dispatched", "call_id": "c9"}],
    }
    return _card(args, kind="post_execution", options=("approve", "reject"), finding=finding, evidence=None,
                 escalations=(2, 5))


def test_post_execution_card_lines_and_keys():
    lines = _render(_post_card())
    assert lines[:9] == [
        f"[{APPROVAL_LABEL}]",
        "ESCALATION  services_stop  outcome mismatch (exact)",
        "Expected   service:Spooler.status = Stopped",
        "Observed   service:Spooler.status = Running",
        "Diff       service:Spooler.status: Stopped -> Running",
        "Settle     3 polls over 41 s; last Running",
        "Rollback   ran, verified",
        "Open ledger services_stop Fax dispatched",
        "Why asked  6.7 response rollback_escalate",
    ]
    assert lines[-1] == "Escalations this run 2/5"
    for keys, action in ((["x", "c"], "approve"), (["h"], "reject"), (["a", "e", "H"], "reject")):
        prompts: list[str] = []
        it = iter(keys)

        def answer(p: str, it=it, prompts=prompts) -> str:
            prompts.append(p)
            return next(it)

        dec = asyncio.run(CLIApprovalPort(Console(record=True), input_fn=answer).request(_post_card()))
        assert dec.action == action and dec.edited_args is None
        assert set(prompts) == {"[c]ontinue / [h]alt: "}


async def test_cancel_during_prompt_returns_promptly():
    release = threading.Event()
    started = threading.Event()

    def blocked(_prompt: str) -> str:
        started.set()
        release.wait(10)
        return "a"

    cli = CLIApprovalPort(Console(record=True), input_fn=blocked)
    task = asyncio.create_task(cli.request(_card({"name": "Spooler"})))
    try:
        while not started.is_set():
            await asyncio.sleep(0.01)
        threads = [t for t in threading.enumerate() if t.name == "gavel-approval-input"]
        assert threads and all(t.daemon for t in threads)
        t0 = time.perf_counter()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert time.perf_counter() - t0 < 1.0
        assert task.cancelled()
    finally:
        release.set()


def test_reversibility_unknown_when_manifest_is_silent():
    args = {"name": "Spooler"}
    lines = _render(_card(args, reversibility=None))
    assert "[destructive, reversibility unknown]" in lines[1]


def test_collateral_without_force_arg_and_settle_seconds_format():
    from gavel.approval.cards import build_escalation_card, evidence
    from gavel.change.types import Preview
    from gavel.intercept.contract import Finding, ToolCall, ToolOutcome
    from gavel.tools.manifest import ToolManifest

    m = ToolManifest(tool="svc_x", server="s", risk="write", model_visible=True, category="c")
    call = ToolCall(id="c1", server="s", name="svc_x", args={"name": "Fax"}, args_hash=sha256_hex({"name": "Fax"}),
                    manifest=m)
    pv = Preview(facts={"name": "Fax", "running_dependents": []}, text="", undo=(), hash="h")
    assert evidence(call, pv)["collateral"] == "running dependents: none"
    f = Finding(detector="d", certainty="exact", severity="error", expected={"service:Fax.status": "Running"},
                observed={"service:Fax": {"status": "Stopped"}}, diff=[], settle_attempts=3, outcome="mismatch",
                recovery_tools=[], rollback_available=False)
    card = build_escalation_card(call, ToolOutcome(status="mismatch", finding=f, response="escalate"), [], 1, 5,
                                 elapsed_s=41.0)
    assert card.finding["settle"] == "3 polls over 41.0 s; last Stopped"


def test_post_execution_card_shows_heuristic_collateral_diff_escaped():
    """Final review I1: design 9.6 asks for the finding's expected-versus-observed diff. A heuristic (collateral)
    finding has no expected effects, so the Diff row is the only place its changes show; every item is escaped."""
    from gavel.approval.cards import build_escalation_card
    from gavel.intercept.contract import Finding, ToolCall, ToolOutcome
    from gavel.tools.manifest import ToolManifest

    m = ToolManifest(tool="services_start", server="s", risk="write", model_visible=True, category="c",
                     reversibility="inverse_op")
    call = ToolCall(id="c1", server="s", name="services_start", args={"name": "Fax"},
                    args_hash=sha256_hex({"name": "Fax"}), manifest=m)
    diff = [{"path": "service:Fax.start_mode", "expected": "Automatic", "observed": "Manual"},
            {"path": "service:Sp\u202eooler.status", "expected": "Running", "observed": "Stopped\x1b[2K"}]
    f = Finding(detector="d", certainty="heuristic", severity="error", expected={}, observed={}, diff=diff,
                settle_attempts=2, outcome="mismatch", recovery_tools=[], rollback_available=True)
    card = build_escalation_card(call, ToolOutcome(status="mismatch", finding=f, response="receipt_escalate"), [], 1, 5)
    lines = _render(card)
    out = "\n".join(lines)
    assert "\u202e" not in out and "\x1b" not in out
    assert "Expected   none" in lines and "Observed   none" in lines
    assert ("Diff       service:Fax.start_mode: Automatic -> Manual; "
            "service:Sp\\u202eooler.status: Running -> Stopped\\x1b[2K") in lines


def test_post_execution_card_diff_none_without_items():
    card = _post_card()
    card = _card(card.args, kind="post_execution", options=("approve", "reject"), evidence=None,
                 finding=card.finding | {"diff": []})
    assert "Diff       none" in _render(card)


def test_card_renders_compensate_as_irreversible():
    lines = _render(_card({"name": "x"}, reversibility="compensate"))
    assert "[destructive, irreversible]" in lines[1]


def test_card_renders_snapshot_restore_as_restorable_without_credentials():
    """M4b-1 D13: snapshot_restore counts as reversible, and the card says what the restore does not bring back."""
    lines = _render(_card({"name": "x"}, reversibility="snapshot_restore"))
    assert "[destructive, restorable from snapshot (stored credentials are not restored)]" in lines[1]
    assert "irreversible" not in lines[1]

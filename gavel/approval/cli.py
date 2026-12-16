"""CLI approval port: renders the evidence-first card and reads the answer (design 4.7, 6.2, 9.6).

Every model- or server-derived value goes through escape_text; Args and Preview through json.dumps, then
escape(c0=False). The prompt runs in a daemon thread, so a cancelled request returns at once (Ctrl+C).
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import json
import threading
from collections.abc import Callable
from typing import Any

from rich.console import Console

from gavel.approval.cards import pick_field, reason_display
from gavel.approval.port import ApprovalDecision
from gavel.cli.escape import escape, escape_text
from gavel.intercept.contract import ApprovalCard

EVIDENCE_ROWS = (("Target", "target"), ("Now", "now"), ("Change", "change"), ("Collateral", "collateral"),
                 ("Undo", "undo"))
INPUT_THREAD = "gavel-approval-input"
NO_PICK_FIELD = "This pick card names no argument (no pick_target: code); Gavel will not offer an edit: reject it."


def _json(value: Any) -> str:
    return escape(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True), c0=False)


def _reversibility(value: str | None) -> str:
    if value == "inverse_op":
        return "reversible by inverse"
    if value == "snapshot_restore":  # M4b-1 D13: the task comes back from its exported XML, credentials do not
        return "restorable from snapshot (stored credentials are not restored)"
    if value is None:  # the manifest does not say (the validator allows None): never claim either way
        return "reversibility unknown"
    return "irreversible"


def _pairs(d: dict) -> str:
    return "; ".join(f"{k} = {v}" for k, v in d.items()) or "none"


def _diff(items: list) -> str:
    """The finding's diff (design 9.6), one `path: expected -> observed` per item; the row escapes it."""
    shown = [f"{d.get('path')}: {d.get('expected')} -> {d.get('observed')}" if isinstance(d, dict) else str(d)
             for d in items]
    return "; ".join(shown) or "none"


class CLIApprovalPort:
    def __init__(self, console: Console, input_fn: Callable[[str], str] | None = None) -> None:
        self.console = console
        self.input_fn = input_fn or console.input

    def _out(self, text: str) -> None:
        # No truncation: fold long lines, never ellipsize; markup/highlight off so text is verbatim.
        self.console.print(text, overflow="fold", crop=False, markup=False, highlight=False)

    def _row(self, label: str, value: object) -> None:
        self._out(f"{label:<10} {escape_text(value)}")

    def render(self, card: ApprovalCard) -> None:
        self._out(f"[{card.label}]")
        if card.kind == "post_execution":
            self._render_post(card)
        else:
            self._render_pre(card)
        self._out("Args: " + _json(card.args))
        self._out(f"Args hash: {escape_text(card.args_hash)}")
        if card.preview:
            self._out("Preview: " + _json(card.preview))
        used, limit = card.escalations
        self._out(f"Escalations this run {used}/{limit}")

    def _render_pre(self, card: ApprovalCard) -> None:
        h = card.args_hash
        rev = _reversibility(card.reversibility)
        cls = f"{card.risk}, {rev}" if card.risk else rev
        self._out(f"APPROVAL REQUIRED  {escape_text(card.tool)}  [{escape_text(cls)}]  "
                  f"args #{escape_text(h[:4])}..{escape_text(h[-3:])}")
        ev = card.evidence
        if ev is not None:
            for label, key in EVIDENCE_ROWS:
                self._row(label, ev.get(key, ""))
        elif card.candidates:
            self._row("Evidence", "none yet (the target is not known: pick it, then the change is shown)")
        else:
            self._row("Evidence", "none (the tool declares no state-derived preview)")
        self._row("Why asked", "; ".join(reason_display(r) for r in card.reasons))
        if ev is not None:
            self._row("Provenance", ev.get("provenance", ""))
        if card.agent_says:
            self._out(f'Agent says (unverified) "{escape_text(card.agent_says)}"')
        if card.candidates:  # D13: a pick card; every name is the machine's, so each is escaped (F21)
            field = pick_field(card)
            self._out(f"Pick the target for '{escape_text(field)}':" if field is not None else NO_PICK_FIELD)
            for n, c in enumerate(card.candidates, 1):
                self._out(f"  {n}. {escape_text(c.get('name'))} ({escape_text(c.get('display_name'))}, "
                          f"{escape_text(c.get('status'))})")

    def _render_post(self, card: ApprovalCard) -> None:
        f = card.finding or {}
        self._out(f"ESCALATION  {escape_text(card.tool)}  outcome {escape_text(f.get('outcome'))} "
                  f"({escape_text(f.get('certainty'))})")
        self._row("Expected", _pairs(f.get("expected") or {}))
        self._row("Observed", _pairs(f.get("observed") or {}))
        self._row("Diff", _diff(f.get("diff") or []))
        self._row("Settle", f.get("settle", ""))
        self._row("Rollback", f.get("rollback", ""))
        entries = f.get("open_ledger") or []
        shown = "; ".join(f"{e.get('tool')} {e.get('target')} {e.get('state')}" for e in entries) or "none"
        self._row("Open ledger", shown)
        if f.get("compensate"):  # D14: an offer to the human, never executed
            self._row("Compensate", f["compensate"])
        self._row("Why asked", f"6.7 response {f.get('response')}")

    async def _ask(self, prompt: str) -> str:
        """input_fn in a daemon thread: a cancelled await returns at once and leaves only that thread behind."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()

        def settle(value: str | None, exc: BaseException | None) -> None:
            if fut.done():
                return  # cancelled meanwhile
            if exc is not None:
                fut.set_exception(exc)
            else:
                fut.set_result(value or "")

        def work() -> None:
            try:
                value, exc = self.input_fn(prompt), None
            except BaseException as e:  # noqa: BLE001 - handed to the awaiting task
                value, exc = None, e
            with contextlib.suppress(RuntimeError):  # the loop closed: nobody is waiting
                loop.call_soon_threadsafe(settle, value, exc)

        threading.Thread(target=work, name=INPUT_THREAD, daemon=True).start()
        return await fut

    async def request(self, card: ApprovalCard) -> ApprovalDecision:
        self.render(card)
        approver = "human:" + getpass.getuser()
        if card.kind == "post_execution":
            while True:
                key = (await self._ask("[c]ontinue / [h]alt: ")).strip().lower()
                if key == "c":
                    return ApprovalDecision("approve", approver)
                if key == "h":
                    return ApprovalDecision("reject", approver)
                self._out("Please answer c or h")
        if "approve" not in card.options:  # a pick card (D13, F2): a number, an edit or a rejection, never approve
            return await self._pick(card, approver)
        while True:
            key = (await self._ask("[a]pprove / [e]dit / [r]eject: ")).strip().lower()
            if key == "a":
                return ApprovalDecision("approve", approver)
            if key == "r":
                return ApprovalDecision("reject", approver)
            if key == "e":
                return await self._edit(approver)
            self._out("Please answer a, e or r")

    async def _edit(self, approver: str) -> ApprovalDecision:
        while True:
            raw = await self._ask("Edited args (JSON object): ")
            try:
                edited = json.loads(raw)
            except json.JSONDecodeError as exc:
                self._out(f"Invalid JSON: {escape_text(str(exc))}")
                continue
            if isinstance(edited, dict):
                return ApprovalDecision("edit", approver, edited)
            self._out("Edited args must be a JSON object")

    async def _pick(self, card: ApprovalCard, approver: str) -> ApprovalDecision:
        """A number edits the argument to that candidate's name (the Pipeline then runs the floor and the whole chain
        on it, and asks for the change itself on a second card); e edits freely; r rejects. A card with no pick code
        names no argument to edit: only r is offered (fail closed, R28)."""
        n, field = len(card.candidates), pick_field(card)
        if field is None:
            self._out(NO_PICK_FIELD)
            while (await self._ask("[r]eject: ")).strip().lower() != "r":
                self._out("Please answer r")
            return ApprovalDecision("reject", approver)
        while True:
            key = (await self._ask(f"[1-{n}] pick / [e]dit / [r]eject: ")).strip().lower()
            if key.isdecimal() and key.isascii() and 1 <= int(key) <= n:
                name = card.candidates[int(key) - 1].get("name")
                return ApprovalDecision("edit", approver, {**card.args, field: name})
            if key == "r":
                return ApprovalDecision("reject", approver)
            if key == "e":
                return await self._edit(approver)
            self._out(f"Please answer a number from 1 to {n}, e or r")


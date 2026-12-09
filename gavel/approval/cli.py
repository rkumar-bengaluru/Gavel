"""CLI approval port: renders the full card and reads a/e/r (design 4.7, 6.2)."""

from __future__ import annotations

import asyncio
import getpass
import json
from collections.abc import Callable

from rich.console import Console

from gavel.approval.port import ApprovalDecision
from gavel.intercept.contract import ApprovalCard


class CLIApprovalPort:
    def __init__(self, console: Console, input_fn: Callable[[str], str] | None = None) -> None:
        self.console = console
        self.input_fn = input_fn or console.input

    def _out(self, text: str) -> None:
        # No truncation: fold long lines, never ellipsize; markup/highlight off so text is verbatim.
        self.console.print(text, overflow="fold", crop=False, markup=False, highlight=False)

    @staticmethod
    def _safe(text: str) -> str:
        """Escape control characters so model-chosen text cannot forge card lines."""
        return "".join(c if c.isprintable() else "\\x" + format(ord(c), "02x") for c in text)

    def render(self, card: ApprovalCard) -> None:
        self._out(f"[{card.label}]")
        self._out(f"Tool: {self._safe(card.tool)}")
        self._out("Args: " + json.dumps(card.args, indent=2, ensure_ascii=False, sort_keys=True))
        self._out(f"Args hash: {card.args_hash}")
        for reason in card.reasons:
            self._out(f"Reason: {self._safe(reason)}")
        if card.preview:
            self._out("Preview: " + json.dumps(card.preview, indent=2, ensure_ascii=False, sort_keys=True))

    async def _ask(self, prompt: str) -> str:
        return await asyncio.to_thread(self.input_fn, prompt)

    async def request(self, card: ApprovalCard) -> ApprovalDecision:
        self.render(card)
        approver = "human:" + getpass.getuser()
        while True:
            key = (await self._ask("[a]pprove / [e]dit / [r]eject: ")).strip().lower()
            if key == "a":
                return ApprovalDecision("approve", approver)
            if key == "r":
                return ApprovalDecision("reject", approver)
            if key == "e":
                while True:
                    raw = await self._ask("Edited args (JSON object): ")
                    try:
                        edited = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        self._out(f"Invalid JSON: {exc}")
                        continue
                    if isinstance(edited, dict):
                        return ApprovalDecision("edit", approver, edited)
                    self._out("Edited args must be a JSON object")
            self._out("Please answer a, e or r")

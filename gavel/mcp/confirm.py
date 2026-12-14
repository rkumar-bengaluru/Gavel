"""WAM's two-step confirm flow (design 6.8, 5.7): its texts and the state machine the Dispatcher runs.

This module imports no MCP name and never touches a session: the Dispatcher hands run_confirm_flow a send_sub
closure that logs each sub-call (its own tool.dispatched and raw tool.result) and sends it. Keeping the machine
here keeps gavel/mcp/dispatch.py under its line cap.

Recovery follows 6.8: a `requested` entry has executed nothing (WAM's gated tools only store a closure), so a
lost answer is resolved through pending_actions and cancel_action, never by confirming an id Gavel did not see
issued; once confirm_action is sent the entry is `dispatched`, and only the verifier's probes may reconcile it.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from gavel.core.canon import canonical
from gavel.intercept import eventbuf
from gavel.intercept.contract import TransportResult

if TYPE_CHECKING:
    from gavel.core.ledger import LedgerHook
    from gavel.intercept.contract import ToolCall

PENDING_MISMATCH = "error: pending_action_mismatch"
NO_PENDING = "No pending actions."
_EXPIRED = re.compile(r"^Confirmation ID '.*' not found or expired\.")


@dataclass(frozen=True)
class Confirmation:
    cid: str
    target: str
    preview: str


class SendSub(Protocol):
    def __call__(self, name: str, args: dict, *, step: str, first: bool = False) -> Awaitable[TransportResult]: ...


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def parse_confirmation(text: str, tool: str) -> Confirmation | None:
    """WAM's answer to a gated tool's first call: {action, target, confirmationId, preview, instruction}."""
    obj = _json(text)
    if not isinstance(obj, dict) or obj.get("action") != tool:
        return None
    cid, target, preview = obj.get("confirmationId"), obj.get("target"), obj.get("preview")
    if not (isinstance(cid, str) and cid and isinstance(target, str) and isinstance(preview, str)):
        return None
    return Confirmation(cid, target, preview)


def expected_params(args: dict, tool: str | None = None) -> dict:
    """The params WAM stores for the request: JSON.stringify drops a force that was not given. processes_kill is
    the one per-tool rule (R5): the fork stores {name?, pid, force, resolvedPids} with force defaulted to false and
    an undefined name dropped, so a pid-only kill (the only kind Gavel sends, D7) stores exactly
    {pid, force, resolvedPids: [pid]}. Every other tool keeps its exact args."""
    if tool == "processes_kill":
        return {"pid": args.get("pid"), "force": args.get("force", False), "resolvedPids": [args.get("pid")]}
    out = copy.deepcopy(args)
    if out.get("force") is None:
        out.pop("force", None)
    return out


def _entries(text: str) -> list[dict] | None:
    """pending_actions' rows, or None when the text is neither "No pending actions." nor well-formed rows."""
    if text.strip() == NO_PENDING:
        return []
    rows = _json(text)
    if isinstance(rows, dict):
        rows = [rows]  # fidelity: unconfirmed (M4 traces): a single object, as ConvertTo-Json would print it
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get("confirmationId"), str)
                and isinstance(row.get("tool"), str) and isinstance(row.get("params"), dict)):
            return None
    return rows


def _same(row: dict, tool: str, params: dict) -> bool:
    try:
        return row["tool"] == tool and canonical(row["params"]) == canonical(params)  # true is not 1
    except (TypeError, ValueError):
        return False


def pending_matches(text: str, cid: str, tool: str, params: dict) -> bool | None:
    """Whether pending_actions holds `cid` for exactly (tool, params). None: the text is unparsable."""
    rows = _entries(text)
    if rows is None:
        return None
    row = next((r for r in rows if r["confirmationId"] == cid), None)
    return row is not None and _same(row, tool, params)


def pending_ids(text: str, tool: str, params: dict) -> list[str] | None:
    """The confirmation ids pending for exactly (tool, params). None: the text is unparsable."""
    rows = _entries(text)
    if rows is None:
        return None
    return [r["confirmationId"] for r in rows if _same(r, tool, params)]


def is_expired(text: str) -> bool:
    return _EXPIRED.match(text) is not None


class ConfirmFlowBuffered(RuntimeError):
    """The confirm flow was asked to run inside a concurrent read batch's CallBuffer (owner decision 3)."""


def check_unbuffered() -> None:
    """Refuse (before tool.dispatched is written) to run the flow under a CallBuffer: its ledger and sub-call
    events would be queued behind the batch instead of written as each phase happens."""
    buf = eventbuf.current()
    if buf is not None:
        raise ConfirmFlowBuffered(f"confirm flow inside a call buffer (armed={buf.armed})")


async def _advance(ledger: LedgerHook | None, to: str, failure_phase: str | None = None) -> None:
    if ledger is not None:
        await ledger.advance(to, failure_phase=failure_phase)  # type: ignore[arg-type]


async def _recover_lost_request(
    call: ToolCall, params: dict, send_sub: SendSub, ledger: LedgerHook | None
) -> None:
    """The first request got no usable answer (timeout, protocol_error): WAM may hold a request Gavel never saw
    issued. Cancel every pending match (never confirm one); no match, or an unreadable list, is expired."""
    listing = await send_sub("pending_actions", {}, step="pending_actions")
    ids = pending_ids(listing.text, call.name, params) if _answered(listing) else None
    if not ids:
        await _advance(ledger, "expired")
        return
    for cid in ids:
        await send_sub("cancel_action", {"confirmationId": cid}, step="cancel_action")
    await _advance(ledger, "cancelled")


def _answered(tr: TransportResult) -> bool:
    return tr.outcome == "returned" and not tr.is_error


async def run_confirm_flow(
    call: ToolCall, args: dict, first_seq: int, send_sub: SendSub, ledger: LedgerHook | None
) -> TransportResult:
    """Run WAM's request -> pending_actions check -> confirm_action, advancing the ledger hook at each phase.

    Returns the result the model's call gets. first_seq is the seq of the call's own tool.dispatched, under
    which send_sub(first=True) sends the first request; every other sub-call gets its own tool.dispatched
    parented to it. The first request is re-sent once (step "rerequest") when WAM answers the confirm
    "expired"; the approval binds the args hash, not WAM's id (6.8)."""
    del first_seq  # the closure carries it; named here for the reader of the log
    params = expected_params(args, call.name)
    step, first = "request", True
    while True:
        req = await send_sub(call.name, args, step=step, first=first)
        if req.outcome == "server_exited":  # WAM is gone, and its pending requests with it
            await _advance(ledger, "expired")
            return req
        if req.outcome != "returned":  # timeout, protocol_error: the request may be held, never executed
            await _recover_lost_request(call, params, send_sub, ledger)
            return req
        if req.is_error:  # refused (blocklist, validation): nothing is held or executed
            await _advance(ledger, "cancelled", "pre_dispatch")
            return req
        conf = parse_confirmation(req.text, call.name)
        if conf is None:  # not a confirmation: it may have executed (confirmation off, or another shape)
            await _advance(ledger, "dispatched")
            return req
        listing = await send_sub("pending_actions", {}, step="pending_actions")
        matched = pending_matches(listing.text, conf.cid, call.name, params) if _answered(listing) else None
        if matched is not True:  # WAM holds something else under this id, or the list is unreadable: never confirm
            await send_sub("cancel_action", {"confirmationId": conf.cid}, step="cancel_action")
            await _advance(ledger, "cancelled")
            return TransportResult(PENDING_MISMATCH, True, {}, harness=True)  # Gavel's words, not WAM's
        await _advance(ledger, "wam_pending")
        await _advance(ledger, "dispatched")  # before the send: from here the confirm may have executed
        res = await send_sub("confirm_action", {"confirmationId": conf.cid}, step="confirm_action")
        if res.outcome != "returned":  # no answer: it may have executed; Task 11's probes reconcile
            await _advance(ledger, "dispatched", "mid_mutation")
            return res
        if res.is_error and is_expired(res.text):  # WAM's TTL ran out: nothing executed
            await _advance(ledger, "expired", "confirm_expired")
            if not first:
                return res  # re-requested once already
            await _advance(ledger, "requested")
            step, first = "rerequest", False
            continue
        return res

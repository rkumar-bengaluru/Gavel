"""The Dispatcher's pre-send ticket checks and its refusal record (design 4.10), moved verbatim out of
gavel/mcp/dispatch.py (M4b-1 D1). Pure: nothing here sends, writes or holds state, and no MCP name is imported.

check_ticket returns the first refusal reason (or None); the Dispatcher keeps the key, the used sets and the
log. `servers` (the Dispatcher's specs) decide where a harness action may go: a rollback ticket for a harness
action is accepted only for exactly harness_action_key(a, servers) (M4b-1 D12, F4). `arg_guarded` (Lock 5's servers,
derived by the Dispatcher from its specs' impls, D24') refuses unsafe arguments outside read-only host mode too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from gavel.change.actions import harness_action_key
from gavel.intercept.contract import Hook
from gavel.intercept.tickets import verify_ticket
from gavel.tools.host_mode import host_allows, host_args_ok

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from gavel.intercept.contract import ApprovalToken, ToolCall
    from gavel.intercept.tickets import DispatchTicket
    from gavel.tools.manifest import ToolKey, ToolManifest
    from gavel.tools.servers import ServerSpec

INTERCEPTOR_ID = "dispatch@1"


def host_refusal(key: ToolKey, manifest: ToolManifest | None, args: object) -> str | None:
    if not host_allows(key, manifest):
        return "read_only_host"
    return None if host_args_ok(args) else "read_only_host_arg"


def check_ticket(
    ticket: DispatchTicket, call: ToolCall, token: ApprovalToken | None, args_hash: str | None,
    checked_at: float | None, rollback_of: ToolManifest | None, *, key: bytes, used_tickets: Collection[str],
    used_tokens: Collection[str], run_id: str, read_only: Collection[str], routes: Callable[[str], bool] | None,
    servers: Sequence[ServerSpec] = (), arg_guarded: frozenset[str],
) -> str | None:
    try:
        valid = verify_ticket(key, ticket)
    except Exception:  # noqa: BLE001 - a ticket that cannot be canonicalised is not ours
        valid = False
    if not valid:
        return "ticket_invalid"
    if not (ticket.purpose == "model_call" and rollback_of is None) and not _rollback_ok(
            ticket.purpose, call, rollback_of, servers):
        return "ticket_purpose_mismatch"
    if call.server in read_only and (refused := host_refusal(
            (call.server, call.name), call.manifest, call.args)) is not None:
        return refused  # Lock 3 (M4a C2)
    if call.server in arg_guarded and not host_args_ok(call.args):
        return "unsafe_arg"  # Lock 5 outside read-only host mode (D24'): a guarded impl, in every mode
    if ticket.ticket_id in used_tickets:
        return "ticket_reused"
    if args_hash is None or args_hash != ticket.args_hash:
        return "args_mismatch"
    if (
        ticket.tool != call.name
        or ticket.run_id != run_id
        or not (ticket.server == call.server == call.manifest.server)
    ):
        return "ticket_mismatch"
    if ticket.approval_id is not None:
        if (
            token is None
            or token.approval_id != ticket.approval_id
            or token.args_hash != ticket.args_hash
            or token.tool != ticket.tool
        ):
            return "approval_mismatch"
        if checked_at is None or not checked_at < token.expires_at:
            return "approval_expired"
        if token.approval_id in used_tokens:
            return "approval_reused"
    if routes is not None and not routes(call.server):
        return "no_transport"  # nothing can serve this server: refuse before tool.dispatched is written
    return None


def _rollback_ok(purpose: object, call: ToolCall, rollback_of: ToolManifest | None,
                 servers: Sequence[ServerSpec]) -> bool:
    """A rollback ticket runs only an inverse of the original call's manifest: a plain inverse tool on the original
    call's server, or a harness action <a> at exactly harness_action_key(a, servers), whose manifest implements <a>
    (D12, F4). A model_call ticket is never one."""
    if purpose != "rollback" or rollback_of is None:
        return False
    steps = rollback_of.inverse or []
    if rollback_of.server == call.server and call.name in {s.tool for s in steps if s.tool is not None}:
        return True
    return any(s.harness_action is not None and call.manifest.implements == s.harness_action
               and harness_action_key(s.harness_action, servers) == (call.server, call.name) for s in steps)


def refusal_payload(
    reason: str, ticket: DispatchTicket, args_hash: str | None, call: ToolCall, checked_at: float | None
) -> dict:
    """The decision.made payload of a refusal. The envelope is the Pipeline's step and carries no approval: the
    ticket's own claims are only data here."""
    return {
        "interceptor": INTERCEPTOR_ID,
        "hook": Hook.WRAP_TOOL.value,
        "verdict": "Deny",
        "reason": reason,
        "latency_ms": 0,
        "mode": "enforce",
        "effective": "Deny",
        "args_hash": args_hash,
        "tool": call.name,
        "call_id": call.id,
        "ticket_step_id": ticket.step_id if isinstance(ticket.step_id, str) else None,
        "ticket_approval_id": ticket.approval_id if isinstance(ticket.approval_id, str) else None,
        **({"token_checked_at": checked_at} if checked_at is not None else {}),
    }

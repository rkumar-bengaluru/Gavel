"""Tool outcomes and the results the batch builds from them (design 4.8, 4.9), moved verbatim out of pipeline.py
and batch.py (M4b-1 D1) to give both line-cap headroom. Both re-import every name here under its old name."""

from __future__ import annotations

from typing import Any

from gavel.core.ports import ToolResult
from gavel.intercept.contract import (
    Allow,
    ApprovalToken,
    Halt,
    Substitute,
    ToolCall,
    ToolOutcome,
    TransportResult,
    Verdict,
    Warn,
    result_text,
)
from gavel.tools.manifest import ToolManifest

CANCELLED_TEXT = "cancelled: sibling rejected"
HALTED_TEXT = "cancelled: run halted"
SIBLING_FAILED_TEXT = "cancelled: sibling dispatch failed"


def _tool_outcome(out: Any) -> ToolOutcome:
    if isinstance(out, Substitute):
        return ToolOutcome(status="unknown", transport=result_text(out.result))
    if not isinstance(out, ToolOutcome):
        raise TypeError(f"wrap returned {type(out).__name__}")
    return out


def _outcome_error(out: ToolOutcome) -> str | None:
    return (out.error or out.status) if out.status in ("error", "not_executed") else None


def _tool_replaced(out: ToolOutcome, inner: ToolOutcome | None) -> bool:
    """A wrap that only annotates (keeps the inner transport result) is not a substitute."""
    return inner is None or out.transport is not inner.transport


def _unknown_manifest(name: str) -> ToolManifest:
    """A tool missing from the manifests is treated as destructive and hidden (fail closed, R4)."""
    return ToolManifest(tool=name, server="unknown", risk="destructive", model_visible=False, category="unknown")


def _stops_batch(decided: tuple[Verdict, ApprovalToken | None, ToolCall, bool]) -> bool:
    """A Halt, or an escalation that did not end allowed, cancels every sibling (design 4.8, R26)."""
    verdict, _, _, escalated = decided
    return isinstance(verdict, Halt) or (escalated and not isinstance(verdict, Allow | Warn))


def _harness(call_id: str, name: str, text: str) -> ToolResult:
    """An error result the harness made for the model call (no server answered it)."""
    return ToolResult(call_id=call_id, name=name, text=text, is_error=True, origin="harness")


def _from_outcome(
    call: ToolCall, outcome: ToolOutcome, produced: tuple[int, TransportResult] | None, approval_id: str | None
) -> ToolResult:
    """origin is "dispatched" only for the very outcome the innermost layer produced: its dispatched_seq and
    the same TransportResult object, unaltered. Any other wrap outcome is "substituted" (rulings C8, R11).
    dispatched_seq is kept only when it is the seq the innermost layer wrote, so a wrap cannot forge one."""
    seq_ok = produced is not None and outcome.dispatched_seq == produced[0]
    tr = outcome.transport
    # not_executed over the innermost's own result (SettleVerifyWrap: WAM cancelled or expired the request) is an
    # annotation: the model sees what the server (or the confirm flow) answered, under its own origin.
    kept = seq_ok and produced is not None and tr is produced[1]
    failed = outcome.status == "error" or (outcome.status == "not_executed" and not kept)
    dispatched = kept and not failed
    if failed:
        text, is_error = f"error: {outcome.error or outcome.status}", True
    else:  # a wrap may still answer with a bare raw_result
        shown = tr if tr is not None else result_text(outcome.raw_result)
        text, is_error = shown.text, shown.is_error or outcome.status == "not_executed"
    shown_outcome = tr.outcome if tr is not None else None
    inner = produced[1] if produced is not None else None
    # What the server answered, kept only when the model was shown something else (a wrap or a failure).
    differs = inner is not None and (text, is_error, shown_outcome) != (inner.text, inner.is_error, inner.outcome)
    return ToolResult(
        call_id=call.id,
        name=call.name,
        text=text,
        is_error=is_error,
        # A harness-made result of a dispatched call (tr.harness) keeps its seq but names no server.
        origin=("harness" if tr.harness else "dispatched") if dispatched and tr is not None else "substituted",
        server=call.server if dispatched and tr is not None and not tr.harness else None,
        dispatched_seq=outcome.dispatched_seq if seq_ok else None,
        approval_id=approval_id,  # the call ran under the token (dispatched or substituted)
        transport_outcome=shown_outcome,
        transport={"text": inner.text, "is_error": inner.is_error, "outcome": inner.outcome} if differs else None,
    )

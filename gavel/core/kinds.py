"""Event kinds (design §3.3 plus the kinds the M0-M2 plan adds). No ad-hoc kinds elsewhere."""

from __future__ import annotations

RUN_STARTED = "run.started"
RUN_FINISHED = "run.finished"
PROMPT_PINNED = "prompt.pinned"
TOOLS_LISTED = "tools.listed"
MANIFEST_LOADED = "manifest.loaded"
CONTEXT_RENDERED = "context.rendered"
MODEL_REQUEST = "model.request"
MODEL_RESPONSE = "model.response"
MODEL_ERROR = "model.error"
TOOL_PROPOSED = "tool.proposed"
ARGS_TRANSFORMED = "args.transformed"
PREVIEW_GENERATED = "preview.generated"
SNAPSHOT_TAKEN = "snapshot.taken"
TOOL_DISPATCHED = "tool.dispatched"
TOOL_RESULT = "tool.result"
SETTLE_POLLED = "settle.polled"
VERIFICATION_COMPLETED = "verification.completed"
ROLLBACK_STARTED = "rollback.started"
ROLLBACK_COMPLETED = "rollback.completed"
RECEIPT_EMITTED = "receipt.emitted"
DECISION_MADE = "decision.made"
APPROVAL_REQUESTED = "approval.requested"
APPROVAL_RESOLVED = "approval.resolved"
LEDGER_OPENED = "ledger.opened"
LEDGER_RECONCILED = "ledger.reconciled"
LEDGER_ADVANCED = "ledger.advanced"  # D16: requested -> wam_pending -> dispatched needs its own kind
BUDGET_TICK = "budget.tick"
STUCK_DETECTED = "stuck.detected"
ESCALATION_RAISED = "escalation.raised"
HANDOFF = "handoff"
FAULT_ARMED = "fault.armed"
FAULT_APPLIED = "fault.applied"
GRADE_COMPUTED = "grade.computed"

# Added by the M0-M2 plan.
INPUT_RECEIVED = "input.received"
STEP_COMPLETED = "step.completed"
OBSERVER_FAILED = "observer.failed"

ALL_KINDS: frozenset[str] = frozenset(
    v for k, v in dict(globals()).items() if k.isupper() and isinstance(v, str)
)

"""Interceptor contract types (design section 4.3)."""

from __future__ import annotations

import copy
import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from gavel.core.canon import sha256_hex
from gavel.core.ports import TransportOutcome

if TYPE_CHECKING:
    from gavel.core.events import Event
    from gavel.intercept.history import HistoryView
    from gavel.models.base import ToolCallReq
    from gavel.tools.manifest import ToolManifest


# The actor of every event the harness itself writes (batch, dispatch, model path and pipeline import it).
ACTOR = "harness"

# Interceptors without a timeout_s attribute use this (pipeline: getattr(i, "timeout_s", DEFAULT_TIMEOUT_S)).
DEFAULT_TIMEOUT_S = 5.0

# Label on every CLI approval card before the broker exists (design 4.7).
APPROVAL_LABEL = "local approval (development mode, VM only)"

# An Escalate whose reason starts with one of these asks the human which target, not whether to make a change
# (M6 D13, F2): it ends the gate chain, its card has no preview, and only edit or reject may answer it. ArgValidate
# emits pick_target:<field>; clarify:<field> is reserved for the clarification of an ambiguous target (7.6).
PICK_PREFIXES = ("pick_target:", "clarify:")


class ReplayDivergence(Exception):
    """Replay could not follow the recording (re-exported by gavel.replay.exact)."""

    def __init__(self, step: int, expected: Any, got: Any, *, at: str = "step") -> None:
        # `at` names what `step` counts: a step, or a model call (a step may make several, M6 D8)
        super().__init__(f"replay diverged at {at} {step}: expected {expected!r}, got {got!r}")
        self.step = step
        self.expected = expected
        self.got = got


class Hook(StrEnum):
    AGENT_STARTUP = "agent_startup"
    INPUT = "input"
    PRE_MODEL_CALL = "pre_model_call"
    POST_MODEL_CALL = "post_model_call"
    PRE_TOOL_CALL = "pre_tool_call"
    POST_TOOL_CALL = "post_tool_call"
    OUTPUT = "output"
    AGENT_SHUTDOWN = "agent_shutdown"
    TOOLS_LIST = "gavel.tools_list"
    WRAP_MODEL = "gavel.wrap_model"
    WRAP_TOOL = "gavel.wrap_tool"
    LOOP_TICK = "gavel.loop_tick"


class Kind(StrEnum):
    GATE = "gate"
    TRANSFORM = "transform"
    WRAP = "wrap"
    OBSERVER = "observer"


Mode = Literal["enforce", "shadow", "off"]


@dataclass(frozen=True, slots=True)
class Finding:
    detector: str
    certainty: Literal["exact", "heuristic"]
    severity: Literal["info", "warn", "error"]
    expected: dict[str, Any]
    observed: dict[str, Any]
    diff: list[dict]
    settle_attempts: int
    outcome: Literal["verified", "mismatch", "unknown"]
    recovery_tools: list[str]
    rollback_available: bool


@dataclass(frozen=True, slots=True)
class ApprovalCard:
    tool: str
    args: dict
    args_hash: str
    reasons: tuple[str, ...]
    label: str
    preview: dict | None = None  # a semantic transform's preview ({"transformed_args": ...}), shown as Preview
    # Evidence-first (design 6.2, 9.6): built from probed facts and the manifest, never from model prose.
    kind: Literal["pre_execution", "post_execution"] = "pre_execution"
    risk: str = ""
    reversibility: str | None = None
    evidence: dict | None = None  # target, now, change, collateral, undo, provenance
    agent_says: str | None = None  # the model's last text, shown as unverified
    escalations: tuple[int, int] = (0, 0)  # (this card's number, the run's budget)
    finding: dict | None = None  # post_execution: expected, observed, diff, settle, rollback, open_ledger, ...
    options: tuple[str, ...] = ("approve", "edit", "reject")
    candidates: tuple[dict, ...] = ()  # a pick card's targets (M6 D13): each {name, display_name, status}


@dataclass(frozen=True, slots=True)
class ApprovalToken:
    approval_id: str
    run_id: str
    step_id: str | None
    tool: str
    args_hash: str
    manifest_hash: str
    policy_hash: str
    preview_hash: str
    approver: str
    expires_at: float
    single_use: bool = True


@dataclass(frozen=True, slots=True)
class Allow:
    pass


@dataclass(frozen=True, slots=True)
class Warn:
    finding: Finding | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Deny:
    reason: str
    model_message: str = ""
    finding: dict | None = None  # ArgValidate's {field, reason, candidates}; logged on decision.made (7.6)

    def __post_init__(self) -> None:
        if not self.model_message:
            object.__setattr__(self, "model_message", self.reason)


@dataclass(frozen=True, slots=True)
class Escalate:
    # card is optional: gates return Escalate(reason) and the pipeline builds the card in resolve_escalation.
    reason: str
    card: ApprovalCard | None = None
    finding: dict | None = None


@dataclass(frozen=True, slots=True)
class Transform:
    patch: list[dict]
    reason: str
    semantic: bool = False
    target: Literal["args", "result"] = "args"


@dataclass(frozen=True, slots=True)
class Substitute:
    result: dict
    reason: str


@dataclass(frozen=True, slots=True)
class Retry:
    after_s: float = 0.0
    max_attempts: int = 1
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Halt:
    reason: str


Verdict = Allow | Warn | Deny | Escalate | Transform | Substitute | Retry | Halt

SEVERITY: dict[type, int] = {
    Halt: 7,
    Deny: 6,
    Escalate: 5,
    Substitute: 4,
    Transform: 3,
    Retry: 2,
    Warn: 1,
    Allow: 0,
}


def merge(verdicts: Iterable[Verdict | None]) -> Verdict:
    """Most severe verdict wins; ties go to the first seen; abstentions are ignored."""
    best: Verdict | None = None
    for v in verdicts:
        if v is None:
            continue
        if type(v) not in SEVERITY:
            raise TypeError(f"invalid verdict: {v!r}")
        if best is None or SEVERITY[type(v)] > SEVERITY[type(best)]:
            best = v
    return best if best is not None else Allow()


@dataclass(frozen=True, slots=True)
class Principal:
    user: str
    host: str
    elevation: Literal["standard", "elevated"]
    session_id: str


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    server: str
    name: str
    args: dict
    args_hash: str
    manifest: ToolManifest
    intent_key: str = ""
    name_as_called: str | None = None  # M6b D7: the alias the model called, when it called one

    @property
    def shown(self) -> str:
        """The tool's name as the model called it: what every model-facing text names (D7)."""
        return self.name_as_called or self.name

    @classmethod
    def from_req(cls, req: ToolCallReq, manifest: ToolManifest) -> ToolCall:
        args = copy.deepcopy(dict(req.args or {}))
        return cls(
            id=req.id,
            server=manifest.server,
            name=req.name,
            args=args,
            args_hash=sha256_hex(args),
            manifest=manifest,
            name_as_called=req.name_as_called,
        )


@dataclass(frozen=True, slots=True)
class InterceptContext:
    hook: Hook
    run_id: str
    step_id: str | None
    seq: int
    mode: Literal["live", "replay", "shadow"]
    principal: Principal
    actor: str
    on_behalf_of: str
    tool: ToolCall | None = None
    model_request: dict | None = None
    model_response: dict | None = None
    preview: dict | None = None
    snapshot_ref: str | None = None
    findings: tuple[Finding, ...] = ()
    history: HistoryView | None = None
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TransportResult:
    """What a transport returned for one tool call. timeout, server_exited and protocol_error all mean the
    call may have left the process with no ack: M3b's ledger maps each to outcome unknown (design 6.8, R8)."""

    text: str
    is_error: bool
    raw: dict
    outcome: TransportOutcome = "returned"
    # True when the harness wrote this result for the call (no server said it), e.g. the confirm flow's
    # pending_action_mismatch: the model's tool.result then has origin "harness", never server:<name>.
    harness: bool = False


# A deeply nested result raises RecursionError from json.dumps: an error result, never a crash.
_SERIALISE_ERRORS = (TypeError, ValueError, RecursionError)


def result_text(x: Any) -> TransportResult:
    """The one serialisation of an in-process result (a local tool's return value, a Substitute)."""
    try:
        text = json.dumps(x, ensure_ascii=False)
    except _SERIALISE_ERRORS as exc:
        return TransportResult(f"error: result not serialisable: {type(exc).__name__}", True, {})
    return TransportResult(text, False, copy.deepcopy(x) if isinstance(x, dict) else {})


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    status: Literal["verified", "mismatch", "unknown", "not_executed", "error"]
    raw_result: dict | None = None
    error: str | None = None
    finding: Finding | None = None
    rolled_back: bool = False
    rollback_verified: bool | None = None
    # The innermost layer sets both; a wrap that substitutes sets its own transport and no dispatched_seq.
    transport: TransportResult | None = None
    dispatched_seq: int | None = None
    # The planned design 6.7 response (gavel.change.response.Response) and the receipt to the model (6.6), as
    # RollbackWrap sets them (Task 13b; SettleVerifyWrap the no-settle response): the batch only hands them off.
    response: str | None = None
    receipt: dict | None = None


class Interceptor(Protocol):
    id: str
    version: str
    kind: Kind
    hooks: frozenset[Hook]
    priority: int
    mode: Mode
    on_error: Literal["deny", "continue"]
    timeout_s: float  # default 5.0 for gates


@runtime_checkable
class Gate(Interceptor, Protocol):
    async def evaluate(self, ctx: InterceptContext) -> Verdict | None: ...


@runtime_checkable
class Wrap(Interceptor, Protocol):
    async def around(
        self,
        ctx: InterceptContext,
        call_next: Callable[[InterceptContext], Awaitable[ToolOutcome]],
    ) -> ToolOutcome: ...


@runtime_checkable
class Observer(Interceptor, Protocol):
    async def on_event(self, event: Event) -> None: ...


class DispatchRefused(Exception):
    """The Dispatcher refused a ticket (defined here so batch.py can catch it without importing gavel.mcp), or the
    executor refused the call before sending it (D8). model_message, when set, is what the model is shown."""

    def __init__(self, reason: str, model_message: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.model_message = model_message

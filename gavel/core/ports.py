"""The port the loop depends on: one governed object (the interceptor Pipeline in production)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, model_validator

from gavel.models.base import ModelRequest, ModelResponse, ToolCallReq, ToolSpec

if TYPE_CHECKING:
    from gavel.core.budgets import BudgetState
    from gavel.core.exposure import CatalogueEntry
    from gavel.core.views import ResultView


# How a transport call ended (contract.TransportResult.outcome); only "returned" means the server answered.
TransportOutcome = Literal["returned", "timeout", "server_exited", "protocol_error"]


class ToolResult(BaseModel):
    """One tool result for the model, with where it came from (design 3.2).

    origin: "dispatched" (the server answered a dispatched call), "substituted" (a wrap answered instead) or
    "harness" (the harness made it for the model call, e.g. a Deny). actor is derived from it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str
    name: str
    text: str
    is_error: bool
    origin: Literal["dispatched", "substituted", "harness"]
    server: str | None = None
    dispatched_seq: int | None = None
    approval_id: str | None = None
    transport_outcome: TransportOutcome | None = None
    # What the innermost transport answered {text, is_error, outcome}, only when the model was shown another.
    transport: dict | None = None
    # A mutating call's verification outcome (outcome.finding, design 6.9) and its planned 6.7 response (allow
    # included); both None when there is no finding (a read, a shadowed SettleVerify: the ledger stays open).
    verification: Literal["verified", "mismatch", "unknown"] | None = None
    response: str | None = None

    @model_validator(mode="after")
    def _dispatched_names_server(self) -> ToolResult:
        if self.origin == "dispatched" and not self.server:
            raise ValueError("a dispatched result names its server")
        return self

    @property
    def actor(self) -> str:
        return f"server:{self.server}" if self.origin == "dispatched" else "harness"


class PipelineHalted(Exception):
    """A gate at a model or lifecycle hook stopped the run; the loop finishes with status "halted"."""

    def __init__(self, reason: str, response: ModelResponse | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.response = response  # set when post_model_call halted: the loop still records it


@dataclass(frozen=True)
class Stop:
    """The loop_tick verdict that ends the run: a merged Halt or Deny. `budget:<name>` marks a budget."""

    reason: str


@runtime_checkable
class GovernedPort(Protocol):
    """The one object the loop runs on: lifecycle hooks (design 9.1), the model call and the tool batch.

    A run cannot be wired from a gated model beside an ungated tool runner, because there is only one port.
    """

    @property
    def halted(self) -> str | None: ...

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        """The tools the model is offered now; re-read on every render."""
        ...

    @property
    def views(self) -> Mapping[str, ResultView]:
        """Tool name -> how its results are shown to the model (render policy v3, C9); passed to every render."""
        ...

    @property
    def catalogue(self) -> tuple[CatalogueEntry, ...]:
        """The visible tools, by the name the model sees (M6 D6); re-read on every call. The core tools search it."""
        ...

    @property
    def aliases(self) -> Mapping[str, str]:
        """Alias -> canonical tool name (M6 D14); empty until overlays set aliases."""
        ...

    async def agent_startup(self) -> None:
        """Write tools.listed, then run the agent_startup gates."""
        ...

    async def input(self, task: str) -> str: ...

    async def loop_tick(self, state: BudgetState) -> Stop | None: ...

    async def output(self, text: str) -> str: ...

    async def agent_shutdown(self) -> None: ...

    async def aclose(self) -> None:
        """Release resources (idempotent). The loop awaits it after run.finished on every exit path."""
        ...

    def fingerprint(self) -> dict:
        """What the port contributes to config.port in run.started (known before agent_startup)."""
        ...

    def final_report(self) -> dict:
        """What the port adds to every run.finished payload (6.9, B9): {"ledger": {verified, unverified, unknown}}
        when any change was attempted, else {}. Synchronous and never raises."""
        ...

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse: ...

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]: ...

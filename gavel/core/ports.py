"""The port the loop depends on: one governed object (the interceptor Pipeline in production)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from gavel.models.base import ModelRequest, ModelResponse, ToolCallReq, ToolSpec

if TYPE_CHECKING:
    from gavel.core.budgets import BudgetState


class ToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    call_id: str
    name: str
    text: str
    is_error: bool
    # Who produced the result (design 3.2): "server:<name>" when the call was dispatched, else "harness".
    actor: str = "harness"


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

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse: ...

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]: ...

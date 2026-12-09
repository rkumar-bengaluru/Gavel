"""Ports the loop depends on. M2's interceptor Pipeline implements the same ports."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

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


class ModelCaller(Protocol):
    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse: ...


class ToolRunner(Protocol):
    specs: tuple[ToolSpec, ...]

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]: ...


class PipelineHalted(Exception):
    """A gate at a model or lifecycle hook stopped the run; the loop finishes with status "halted"."""

    def __init__(self, reason: str, response: ModelResponse | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.response = response  # set when post_model_call halted: the loop still records it


@runtime_checkable
class Lifecycle(Protocol):
    """The lifecycle hooks of design 9.1. The loop calls them when its model port implements them."""

    @property
    def halted(self) -> str | None: ...

    async def agent_startup(self) -> None: ...

    async def input(self, task: str) -> str: ...

    async def loop_tick(self, state: BudgetState) -> Any: ...  # the merged loop_tick Verdict

    async def output(self, text: str) -> str: ...

    async def agent_shutdown(self) -> None: ...

    def interceptors_fingerprint(self) -> list[dict]: ...

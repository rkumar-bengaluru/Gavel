"""Ports the loop depends on. M2's interceptor Pipeline implements the same ports."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from gavel.models.base import ModelRequest, ModelResponse, ToolCallReq, ToolSpec


class ToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    call_id: str
    name: str
    text: str
    is_error: bool


class ModelCaller(Protocol):
    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse: ...


class ToolRunner(Protocol):
    specs: tuple[ToolSpec, ...]

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]: ...

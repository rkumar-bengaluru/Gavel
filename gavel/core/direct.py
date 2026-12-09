"""M1 direct implementations of the ports (no interceptors). They append no events."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence

from gavel.core.events import EventLog
from gavel.core.ports import ToolResult
from gavel.models.base import ModelAdapter, ModelRequest, ModelResponse, ToolCallReq, ToolSpec


class DirectModelCaller:
    def __init__(self, adapter: ModelAdapter, log: EventLog) -> None:
        self.adapter = adapter
        self.log = log

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse:
        return await self.adapter.complete(req)


class DirectToolRunner:
    def __init__(self, tools: Mapping[str, tuple[ToolSpec, Callable[[dict], dict]]], log: EventLog) -> None:
        self.tools = dict(tools)
        self.log = log
        self.specs = tuple(spec for spec, _ in self.tools.values())

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]:
        return [self._run_one(c) for c in calls]

    def _run_one(self, c: ToolCallReq) -> ToolResult:
        def res(text: str, is_error: bool, actor: str = "harness") -> ToolResult:
            return ToolResult(call_id=c.id, name=c.name, text=text, is_error=is_error, actor=actor)

        if c.parse_error is not None:
            return res(f"error: could not parse arguments: {c.parse_error}", True)
        entry = self.tools.get(c.name)
        if entry is None:
            avail = ", ".join(sorted(self.tools))
            return res(f"error: unknown tool '{c.name}'. Available tools: {avail}", True)
        try:
            return res(json.dumps(entry[1](c.args or {}), ensure_ascii=False), False, "server:toy")
        except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
            return res(f"error: {type(exc).__name__}: {exc}", True, "server:toy")

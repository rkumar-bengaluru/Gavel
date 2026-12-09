import json
import os
from collections.abc import Callable, Mapping, Sequence

from gavel.core.events import EventLog
from gavel.core.ports import ToolResult
from gavel.models.base import ModelAdapter, ModelRequest, ModelResponse, ToolCallReq, ToolSpec

os.environ["PYTHONUTF8"] = "1"


def wait_until(pred, timeout: float, interval: float = 0.05) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise TimeoutError("condition not met in time")


def line_count(path) -> int:
    try:
        return open(path, "rb").read().count(b"\n")
    except OSError:
        return 0


def make_response(text="", tool_calls=(), stop_reason=None, model="fake-model"):
    from gavel.models.base import ModelResponse, Usage

    return ModelResponse(
        text=text,
        tool_calls=tuple(tool_calls),
        usage=Usage(input=10, output=5),
        latency_ms=1,
        provider_request_id=None,
        stop_reason=stop_reason or ("tool_use" if tool_calls else "end_turn"),
        model=model,
        provider_blocks=None,
        raw={},
    )


class FakeAdapter:
    """Scripted ModelAdapter: items are ModelResponse (returned) or BaseException (raised)."""

    def __init__(self, profile, script):
        self.profile = profile
        self.script = list(script)
        self.requests = []

    def build_payload(self, req) -> dict:
        return {"fake": True, "request": req.model_dump(mode="json")}

    async def complete(self, req):
        self.requests.append(req)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class ScriptedApprovalPort:
    """ApprovalPort that replays scripted decisions and records the cards it received."""

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.cards = []

    async def request(self, card):
        self.cards.append(card)
        return self.decisions.pop(0)


class RecordingTransport:
    """ToolTransport that records every call it receives; it serves any tool name."""

    def __init__(self):
        self.calls = []

    async def call(self, server, name, args):
        self.calls.append((server, name, args))
        return {"ok": name, "n": len(self.calls)}


# --- M1 direct ports (no interceptors), test-only since the final review (I5): a production runner that
# called tool functions directly could be wired beside a Pipeline and bypass every gate. ---------------


class DirectModelCaller:
    """M1 ModelCaller: the adapter, no gates. Appends no events."""

    def __init__(self, adapter: ModelAdapter, log: EventLog) -> None:
        self.adapter = adapter
        self.log = log

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse:
        return await self.adapter.complete(req)


class DirectToolRunner:
    """M1 ToolRunner: calls tool functions directly. Never wire it beside a Pipeline."""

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

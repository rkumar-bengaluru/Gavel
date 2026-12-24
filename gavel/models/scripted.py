"""A scripted model: replies from a fixed list, no network, no key. For an embedder's free end-to-end check (Court's
`--worker fake` through Harbor). Moved down from Admin's gavelport (M3 D)."""
from __future__ import annotations

from gavel.models.base import ModelResponse, ToolCallReq, Usage


def reply(calls=(), text: str = "") -> ModelResponse:
    return ModelResponse(text=text, tool_calls=tuple(calls), usage=Usage(input=0, output=0), latency_ms=0,
                         provider_request_id=None, stop_reason="tool_use" if calls else "end_turn",
                         model="scripted", provider_blocks=None, raw={})


def probe_script() -> list[ModelResponse]:
    """One `shell` call that shows where the run landed, then a final answer."""
    return [reply([ToolCallReq(id="fake-1", name="shell", args={"command": "pwd && ls -la"})]),
            reply([], "done (scripted fake worker)")]


class ScriptedAdapter:
    def __init__(self, profile, script: list[ModelResponse] | None = None) -> None:
        self.profile = profile
        self.script = list(script) if script is not None else probe_script()

    def preflight(self) -> None:
        return None

    def build_payload(self, req) -> dict:
        return {"fake": True}

    async def complete(self, req) -> ModelResponse:
        if not self.script:
            raise RuntimeError("scripted model: the script is used up")
        return self.script.pop(0)

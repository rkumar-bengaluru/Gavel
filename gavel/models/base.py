from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from gavel.core.canon import sha256_hex
from gavel.models.profiles import ModelProfile


class ToolSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    input_schema: dict


class ToolCallReq(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    args: dict | None = None
    raw_args: str | None = None
    parse_error: str | None = None


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: tuple[ToolCallReq, ...] = ()
    tool_call_id: str | None = None
    is_error: bool = False
    provider_blocks: list[dict] | None = None
    provider: str | None = None


class ModelRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...]
    max_tokens: int
    seed: int | None
    sampling: dict
    response_schema: dict | None = None


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: int
    output: int
    cached_input: int = 0


class ModelResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    tool_calls: tuple[ToolCallReq, ...]
    usage: Usage
    latency_ms: int
    provider_request_id: str | None
    stop_reason: str
    model: str
    provider_blocks: list[dict] | None
    raw: dict


def request_hash(req: ModelRequest) -> str:
    return sha256_hex(req.model_dump(mode="json"))


class ModelUnavailable(Exception):
    pass


class ModelRefused(Exception):
    pass


@runtime_checkable
class ModelAdapter(Protocol):
    profile: ModelProfile

    def build_payload(self, req: ModelRequest) -> dict: ...

    async def complete(self, req: ModelRequest) -> ModelResponse: ...

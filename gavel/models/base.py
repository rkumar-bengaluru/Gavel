from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from gavel.core.canon import sha256_hex
from gavel.models.profiles import ModelProfile


def _drop_empty(data: dict, names: tuple[str, ...]) -> dict:
    # Only fields M6 added are dropped while unset, so M4b-1 dumps and hashes stay byte-identical (P3).
    return {k: v for k, v in data.items() if not (k in names and v in (None, ""))}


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
    # M6b D7: the alias the model called, set by the loop when it maps one; never dumped, so no hash changes (F4)
    name_as_called: str | None = Field(default=None, exclude=True)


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
    phase: str | None = None
    part: str | None = None
    think: bool | None = None

    @model_serializer(mode="wrap")
    def _ser(self, handler):
        return _drop_empty(handler(self), ("phase", "part", "think"))


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: int
    output: int
    cached_input: int = 0
    thinking: int | None = None

    @model_serializer(mode="wrap")
    def _ser(self, handler):
        return _drop_empty(handler(self), ("thinking",))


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
    thinking: str = ""

    @model_serializer(mode="wrap")
    def _ser(self, handler):
        return _drop_empty(handler(self), ("thinking",))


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

    def preflight(self) -> None:
        """Check the model is there before a study runs (M6b D5, F10): raises on failure, generates nothing and is
        not a run. Ollama's asks `POST /api/show`. A Protocol supplies no default to its implementers, so an adapter
        need not define it: the study runner calls it through `getattr(adapter, "preflight", None)`, and an adapter
        without it is skipped."""

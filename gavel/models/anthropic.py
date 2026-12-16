from __future__ import annotations

import time

import anthropic
import httpx2

from gavel.models._util import parse_tool_call
from gavel.models.base import (
    Message,
    ModelRequest,
    ModelResponse,
    ModelUnavailable,
    Usage,
)
from gavel.models.profiles import ModelProfile

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicAdapter:
    def __init__(
        self,
        profile: ModelProfile,
        *,
        http_client: httpx2.AsyncClient | None = None,
        api_key: str | None = None,
        max_retries: int = 2,
    ) -> None:
        self.profile = profile
        kwargs: dict = {"http_client": http_client, "max_retries": max_retries}
        if api_key is not None:
            kwargs["api_key"] = api_key
        self.client = anthropic.AsyncAnthropic(**kwargs)

    @staticmethod
    def _assistant_content(m: Message) -> str | list[dict]:
        if m.provider == "anthropic" and m.provider_blocks:
            return m.provider_blocks
        blocks: list[dict] = []
        if m.text:
            blocks.append({"type": "text", "text": m.text})
        for tc in m.tool_calls:
            blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.args or {}})
        return blocks

    def build_payload(self, req: ModelRequest) -> dict:
        if req.response_schema is not None or req.think is not None:
            raise ValueError("AnthropicAdapter takes no response_schema or think; the frontier profile never sets them")
        messages: list[dict] = []
        for m in req.messages:
            if m.role == "assistant":
                messages.append({"role": "assistant", "content": self._assistant_content(m)})
            elif m.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id,
                    "content": m.text,
                    "is_error": m.is_error,
                }
                prev = messages[-1] if messages else None
                if prev and prev["role"] == "user" and isinstance(prev["content"], list) and (
                    prev["content"] and prev["content"][-1].get("type") == "tool_result"
                ):
                    prev["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
            else:
                messages.append({"role": "user", "content": m.text})
        payload: dict = {
            "model": self.profile.model,
            "max_tokens": req.max_tokens,
            "system": req.system,
            "messages": messages,
            "thinking": {"type": "adaptive"},
        }
        if req.tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in req.tools
            ]
        if self.profile.fallbacks:
            payload["betas"] = [FALLBACK_BETA]
            payload["fallbacks"] = self.profile.fallbacks
        return payload

    async def complete(self, req: ModelRequest) -> ModelResponse:
        payload = self.build_payload(req)
        t0 = time.perf_counter()
        try:
            if self.profile.fallbacks:
                resp = await self.client.beta.messages.create(**payload)
            else:
                resp = await self.client.messages.create(**payload)
        except (anthropic.APIConnectionError, anthropic.NotFoundError) as e:
            raise ModelUnavailable(f"Anthropic API unavailable for model {self.profile.model}: {e!r}") from e
        latency_ms = int((time.perf_counter() - t0) * 1000)
        blocks = [b.model_dump(mode="json", exclude_none=True) for b in resp.content]
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = tuple(
            parse_tool_call(b.id, b.name, b.input) for b in resp.content if b.type == "tool_use"
        )
        u = resp.usage
        return ModelResponse(
            text=text,
            tool_calls=calls,
            usage=Usage(
                input=u.input_tokens or 0,
                output=u.output_tokens or 0,
                cached_input=getattr(u, "cache_read_input_tokens", None) or 0,
            ),
            latency_ms=latency_ms,
            provider_request_id=getattr(resp, "_request_id", None) or resp.id,
            stop_reason=resp.stop_reason or "end_turn",
            model=resp.model or self.profile.model,
            provider_blocks=blocks,
            raw=resp.model_dump(mode="json"),
        )

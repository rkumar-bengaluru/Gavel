from __future__ import annotations

import json
import os
import time

import httpx
import openai

from gavel.models._util import parse_tool_call
from gavel.models.base import (
    ModelRequest,
    ModelResponse,
    ModelUnavailable,
    Usage,
)
from gavel.models.profiles import ModelProfile

STOP_REASONS = {"stop": "end_turn", "length": "max_tokens"}


class OpenAICompat:
    def __init__(self, profile: ModelProfile, *, http_client: httpx.AsyncClient | None = None,
                 api_key: str | None = None, route: dict | None = None, cutoff_retries: int = 0,
                 max_retries: int = 2) -> None:
        """api_key (M3 C2): the embedder's key, held in memory; absent, OPENAI_API_KEY as before.
        route (M3 D): extra request-body fields that choose where the call runs, e.g. OpenRouter's
        {"provider": {"only": [...], "allow_fallbacks": False}}; not part of the payload, which is what is asked.
        cutoff_retries (M3 D, review C1): a reply cut off at max_tokens with no tool call (all of it spent thinking)
        is asked again, this many times at most; the usage of every try is counted. Inside one call, so the log
        records one reply and replay is unchanged.
        max_retries (M3 D, 2026-12-24 Kimi run): the client library's own retries of a 429 or a 5xx, with backoff and
        Retry-After honoured; a hosted endpoint's per-minute token limit needs more than the default 2."""
        if not profile.base_url:  # never fall back to the client's default host with someone's key
            raise ValueError(f"profile {profile.name}: openai_compat needs base_url (a profile field or override)")
        self.profile = profile
        self.route = dict(route or {})
        self.cutoff_retries = cutoff_retries
        self.client = openai.AsyncOpenAI(
            base_url=profile.base_url,
            api_key=api_key or os.environ.get("OPENAI_API_KEY", "not-needed"),
            http_client=http_client,
            max_retries=max_retries,
        )

    def build_payload(self, req: ModelRequest) -> dict:
        if req.think is not None:
            raise ValueError("OpenAICompat has no think mapping; refusing rather than dropping it")
        messages: list[dict] = [{"role": "system", "content": req.system}]
        for m in req.messages:
            if m.role == "assistant":
                msg: dict = {"role": "assistant", "content": m.text}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.args, ensure_ascii=False)
                                if tc.args is not None
                                else (tc.raw_args if tc.raw_args is not None else "{}"),
                            },
                        }
                        for tc in m.tool_calls
                    ]
                messages.append(msg)
            elif m.role == "tool":
                messages.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.text})
            else:
                messages.append({"role": "user", "content": m.text})
        payload: dict = {"model": self.profile.model, "messages": messages}
        payload.update({k: v for k, v in req.sampling.items() if k != "seed"})
        if req.seed is not None:
            payload["seed"] = req.seed
        payload["max_tokens"] = req.max_tokens
        if req.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in req.tools
            ]
        if req.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": req.response_schema, "strict": True},
            }
        return payload

    async def complete(self, req: ModelRequest) -> ModelResponse:
        out = await self._complete_once(req)
        for _ in range(self.cutoff_retries):
            if out.stop_reason != "max_tokens" or out.tool_calls:
                break
            again = await self._complete_once(req)
            u, a = out.usage, again.usage
            out = again.model_copy(update={"usage": u.model_copy(update={
                "input": u.input + a.input, "output": u.output + a.output,
                "cached_input": u.cached_input + a.cached_input})})
        return out

    async def _complete_once(self, req: ModelRequest) -> ModelResponse:
        payload = self.build_payload(req)
        t0 = time.perf_counter()
        try:
            resp = await self.client.chat.completions.create(**payload, **({"extra_body": self.route} if self.route else {}))
        except (openai.APIConnectionError, openai.NotFoundError, openai.APITimeoutError) as e:
            raise ModelUnavailable(
                f"OpenAI-compatible server at {self.profile.base_url} unavailable "
                f"for model {self.profile.model}: {e!r}"
            ) from e
        latency_ms = int((time.perf_counter() - t0) * 1000)
        choice = resp.choices[0]
        msg = choice.message
        calls = tuple(
            parse_tool_call(tc.id, tc.function.name, tc.function.arguments)
            for tc in (msg.tool_calls or [])
            if tc.type == "function"
        )
        u = resp.usage
        details = getattr(u, "prompt_tokens_details", None) if u else None
        usage = Usage(
            input=u.prompt_tokens if u else 0,
            output=u.completion_tokens if u else 0,
            cached_input=(details.cached_tokens or 0) if details else 0,
        )
        finish = choice.finish_reason
        return ModelResponse(
            text=msg.content or "",
            tool_calls=calls,
            usage=usage,
            latency_ms=latency_ms,
            provider_request_id=resp.id,
            stop_reason="tool_use" if calls else STOP_REASONS.get(finish, finish),
            model=resp.model or self.profile.model,
            provider_blocks=None,
            raw=resp.model_dump(),
        )

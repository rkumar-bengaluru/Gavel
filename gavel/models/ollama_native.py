from __future__ import annotations

import asyncio
import math
import time

import httpx

from gavel.models._util import parse_tool_call
from gavel.models.base import (
    ModelRequest,
    ModelResponse,
    ModelUnavailable,
    ToolCallReq,
    Usage,
)
from gavel.models.profiles import ModelProfile

DEFAULT_BASE_URL = "http://localhost:11434"
TIMEOUT_S = 600
PREFLIGHT_TIMEOUT_S = 30


class OllamaNative:
    def __init__(
        self,
        profile: ModelProfile,
        *,
        client: httpx.AsyncClient | None = None,
        retries: int = 3,
        backoff_s: float = 1.0,
    ) -> None:
        self.profile = profile
        self.client = client
        self.retries = retries
        self.backoff_s = backoff_s
        self.base_url = (profile.base_url or DEFAULT_BASE_URL).rstrip("/")

    def build_payload(self, req: ModelRequest) -> dict:
        names: dict[str, str] = {}
        messages: list[dict] = [{"role": "system", "content": req.system}]
        for m in req.messages:
            if m.role == "assistant":
                msg: dict = {"role": "assistant", "content": m.text}
                if m.tool_calls:
                    for tc in m.tool_calls:
                        names[tc.id] = tc.name
                    msg["tool_calls"] = [
                        {"function": {"name": tc.name, "arguments": tc.args if tc.args is not None else {}}}
                        for tc in m.tool_calls
                    ]
                messages.append(msg)
            elif m.role == "tool":
                messages.append(
                    {"role": "tool", "content": m.text, "tool_name": names.get(m.tool_call_id or "", "")}
                )
            else:
                messages.append({"role": "user", "content": m.text})
        options = {k: v for k, v in req.sampling.items() if k != "seed"}
        if req.seed is not None:
            options["seed"] = req.seed
        if self.profile.num_ctx is not None:
            options["num_ctx"] = self.profile.num_ctx
        options["num_predict"] = req.max_tokens
        payload: dict = {
            "model": self.profile.model,
            "messages": messages,
            "stream": False,
            "options": options,
        }
        if req.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in req.tools
            ]
        if req.response_schema is not None:
            payload["format"] = req.response_schema
        if req.think is not None:
            payload["think"] = req.think
        return payload

    def _unavailable(self, detail: str) -> ModelUnavailable:
        return ModelUnavailable(
            f"Ollama at {self.base_url} unavailable for model {self.profile.model}: {detail}"
        )

    async def _post(self, client: httpx.AsyncClient, payload: dict) -> dict:
        url = f"{self.base_url}/api/chat"
        err = ""
        for attempt in range(self.retries):
            try:
                resp = await client.post(url, json=payload)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                err = repr(e)
            else:
                if resp.status_code < 400:
                    return resp.json()
                text = resp.text
                if resp.status_code < 500:
                    if resp.status_code == 404:
                        raise self._unavailable(
                            f"model not found; try `ollama pull {self.profile.model}` ({text})"
                        )
                    raise self._unavailable(f"HTTP {resp.status_code}: {text}")
                err = f"HTTP {resp.status_code}: {text}"
            if attempt < self.retries - 1:
                await asyncio.sleep(self.backoff_s * (2**attempt))
        raise self._unavailable(f"failed after {self.retries} attempts: {err}")

    def preflight(self) -> None:
        """M6b D5 (F10): one `POST /api/show` for the profile's model, which neither generates nor loads it; called
        synchronously, before any run. ModelUnavailable when Ollama is unreachable or does not have the model."""
        asyncio.run(self._show())

    async def _show(self) -> None:
        url, payload = f"{self.base_url}/api/show", {"model": self.profile.model}
        try:
            if self.client is not None:
                resp = await self.client.post(url, json=payload)
            else:
                async with httpx.AsyncClient(timeout=PREFLIGHT_TIMEOUT_S) as client:
                    resp = await client.post(url, json=payload)
        except (httpx.TransportError, httpx.TimeoutException) as e:
            raise self._unavailable(repr(e)) from e
        if resp.status_code == 404:
            raise self._unavailable(f"model not found; try `ollama pull {self.profile.model}` ({resp.text})")
        if resp.status_code >= 400:
            raise self._unavailable(f"HTTP {resp.status_code}: {resp.text}")

    async def complete(self, req: ModelRequest) -> ModelResponse:
        payload = self.build_payload(req)
        t0 = time.perf_counter()
        if self.client is not None:
            data = await self._post(self.client, payload)
        else:
            async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
                data = await self._post(client, payload)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        msg = data.get("message") or {}
        calls = tuple(self._parse_call(i, tc) for i, tc in enumerate(msg.get("tool_calls") or []))
        thinking = msg.get("thinking") or ""
        # eval_count already includes thinking tokens; usage.thinking is an estimate and is never added to output.
        usage = Usage(
            input=data.get("prompt_eval_count", 0),
            output=data.get("eval_count", 0),
            thinking=math.ceil(len(thinking) / 4) if thinking else None,
        )
        stop = "max_tokens" if data.get("done_reason") == "length" else "end_turn"
        return ModelResponse(
            text=msg.get("content") or "",
            tool_calls=calls,
            usage=usage,
            thinking=thinking,
            latency_ms=latency_ms,
            provider_request_id=None,
            stop_reason="tool_use" if calls else stop,
            model=data.get("model") or self.profile.model,
            provider_blocks=None,
            raw=data,
        )

    @staticmethod
    def _parse_call(i: int, tc: dict) -> ToolCallReq:
        fn = tc.get("function") or {}
        name, args = fn.get("name", ""), fn.get("arguments", {})
        return parse_tool_call(f"call_{i}", name, args)

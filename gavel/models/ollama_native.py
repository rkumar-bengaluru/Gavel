from __future__ import annotations

import asyncio
import json
import time

import httpx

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
        return ModelResponse(
            text=msg.get("content") or "",
            tool_calls=calls,
            usage=Usage(input=data.get("prompt_eval_count", 0), output=data.get("eval_count", 0)),
            latency_ms=latency_ms,
            provider_request_id=None,
            stop_reason="tool_use" if calls else "end_turn",
            model=data.get("model") or self.profile.model,
            provider_blocks=None,
            raw=data,
        )

    @staticmethod
    def _parse_call(i: int, tc: dict) -> ToolCallReq:
        fn = tc.get("function") or {}
        name, args = fn.get("name", ""), fn.get("arguments", {})
        cid = f"call_{i}"
        if isinstance(args, str):
            try:
                parsed = json.loads(args)
            except json.JSONDecodeError as e:
                return ToolCallReq(id=cid, name=name, args=None, raw_args=args, parse_error=str(e))
            if not isinstance(parsed, dict):
                return ToolCallReq(
                    id=cid, name=name, args=None, raw_args=args, parse_error="arguments not an object"
                )
            return ToolCallReq(id=cid, name=name, args=parsed)
        return ToolCallReq(id=cid, name=name, args=args if isinstance(args, dict) else {})

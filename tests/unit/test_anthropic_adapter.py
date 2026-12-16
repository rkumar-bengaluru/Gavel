from __future__ import annotations

import json
import os

import httpx2
import pytest

from gavel.models.anthropic import AnthropicAdapter
from gavel.models.base import Message, ModelRequest, ModelUnavailable, ToolCallReq, ToolSpec
from gavel.models.profiles import load_profile

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}
BLOCKS = [
    {"type": "thinking", "thinking": "hmm", "signature": "sig"},
    {"type": "tool_use", "id": "tu_1", "name": "word_count", "input": {"text": "a b"}},
]


def _req(messages=None) -> ModelRequest:
    p = load_profile("claude-opus")
    return ModelRequest(
        system="You are Gavel.",
        messages=messages or (Message(role="user", text="hi"),),
        tools=(ToolSpec(name="word_count", description="Count words", input_schema=SCHEMA),),
        max_tokens=p.max_tokens,
        seed=7,
        sampling={},
    )


def _adapter(handler, profile=None) -> AnthropicAdapter:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return AnthropicAdapter(profile or load_profile("claude-opus"), http_client=client, api_key="test", max_retries=0)


def _msg(content, stop="end_turn", model="claude-opus-5-5") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 3},
    }


async def test_payload_shape():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta", "")
        seen["path"] = request.url.path
        return httpx2.Response(200, json=_msg([{"type": "text", "text": "ok"}]))

    a = _adapter(handler)
    req = _req(
        (
            Message(role="user", text="count"),
            Message(role="assistant", text="", provider="anthropic", provider_blocks=BLOCKS),
            Message(role="tool", tool_call_id="tu_1", text="2"),
            Message(role="tool", tool_call_id="tu_2", text="boom", is_error=True),
            Message(
                role="assistant",
                text="plain",
                tool_calls=(ToolCallReq(id="tu_3", name="word_count", args={"text": "x"}),),
            ),
        )
    )
    await a.complete(req)
    b = seen["body"]
    assert seen["path"] == "/v1/messages"
    assert b["model"] == "claude-opus-5-5"
    assert b["system"] == "You are Gavel."
    assert b["max_tokens"] == 16000
    assert b["thinking"] == {"type": "adaptive"}
    for k in ("temperature", "top_p", "top_k", "tool_choice", "seed"):
        assert k not in b
    assert b["tools"] == [{"name": "word_count", "description": "Count words", "input_schema": SCHEMA}]
    assert b["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen["beta"]
    m = b["messages"]
    assert m[0] == {"role": "user", "content": "count"}
    assert m[1] == {"role": "assistant", "content": BLOCKS}
    assert m[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "tu_1", "content": "2", "is_error": False},
            {"type": "tool_result", "tool_use_id": "tu_2", "content": "boom", "is_error": True},
        ],
    }
    assert m[3] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "plain"},
            {"type": "tool_use", "id": "tu_3", "name": "word_count", "input": {"text": "x"}},
        ],
    }
    assert len(m) == 4
    assert a.build_payload(req)["fallbacks"] == "default"


async def test_no_fallbacks_uses_plain_endpoint():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta")
        return httpx2.Response(200, json=_msg([{"type": "text", "text": "ok"}]))

    p = load_profile("claude-opus").model_copy(update={"fallbacks": None})
    a = _adapter(handler, p)
    assert "fallbacks" not in a.build_payload(_req()) and "betas" not in a.build_payload(_req())
    await a.complete(_req())
    assert "fallbacks" not in seen["body"]
    assert not seen["beta"]


async def test_response_mapping():
    content = [
        {"type": "thinking", "thinking": "hmm", "signature": "sig"},
        {"type": "text", "text": "Counting."},
        {"type": "tool_use", "id": "tu_1", "name": "word_count", "input": {"text": "a b"}},
    ]
    a = _adapter(lambda r: httpx2.Response(200, json=_msg(content, "tool_use", "claude-fallback-x")))
    r = await a.complete(_req())
    assert r.text == "Counting."
    assert r.tool_calls == (ToolCallReq(id="tu_1", name="word_count", args={"text": "a b"}),)
    assert [b["type"] for b in r.provider_blocks] == ["thinking", "text", "tool_use"]
    assert r.provider_blocks[0]["signature"] == "sig"
    assert (r.usage.input, r.usage.output, r.usage.cached_input) == (10, 5, 3)
    assert r.stop_reason == "tool_use"
    assert r.model == "claude-fallback-x"
    assert r.provider_request_id
    assert r.raw["id"] == "msg_1"


async def test_refusal():
    a = _adapter(lambda r: httpx2.Response(200, json=_msg([], "refusal")))
    r = await a.complete(_req())
    assert r.stop_reason == "refusal"
    assert r.tool_calls == ()


async def test_connection_error_is_model_unavailable():
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    with pytest.raises(ModelUnavailable, match="claude-opus-5-5"):
        await _adapter(handler).complete(_req())


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("GAVEL_LIVE_ANTHROPIC") != "1", reason="set GAVEL_LIVE_ANTHROPIC=1")
async def test_live_claude():
    a = AnthropicAdapter(load_profile("claude-opus"))
    r = await a.complete(_req((Message(role="user", text="Say hello in one word."),)))
    assert r.stop_reason in {"end_turn", "max_tokens", "refusal"}


@pytest.mark.parametrize("update", [{"response_schema": SCHEMA}, {"think": True}, {"think": False}])
def test_anthropic_refuses_schema_or_think(update):
    a = _adapter(lambda r: httpx2.Response(200, json={}))
    with pytest.raises(ValueError):
        a.build_payload(_req().model_copy(update=update))

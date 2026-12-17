from __future__ import annotations

import os

import httpx
import pytest

from gavel.models.base import (
    Message,
    ModelRequest,
    ModelUnavailable,
    ToolCallReq,
    ToolSpec,
    Usage,
)
from gavel.models.ollama_native import OllamaNative
from gavel.models.profiles import load_profile

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}


def _req(messages=None) -> ModelRequest:
    p = load_profile("test-frontier")
    return ModelRequest(
        system="You are Gavel.",
        messages=messages or (Message(role="user", text="hi"),),
        tools=(ToolSpec(name="word_count", description="Count words", input_schema=SCHEMA),),
        max_tokens=p.max_tokens,
        seed=7,
        sampling=p.sampling,
    )


def _adapter(handler, **kw) -> OllamaNative:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OllamaNative(load_profile("test-frontier"), client=client, **kw)


def _ok(body: dict):
    return lambda request: httpx.Response(200, json=body)


def test_payload_shape():
    a = _adapter(_ok({}))
    call = ToolCallReq(id="call_0", name="word_count", args={"text": "a b"})
    req = _req(
        (
            Message(role="user", text="count"),
            Message(role="assistant", text="ok", tool_calls=(call,)),
            Message(role="tool", text="2", tool_call_id="call_0"),
        )
    )
    p = a.build_payload(req)
    assert p["model"] == "qwen3:8b"
    assert p["stream"] is False
    assert p["messages"][0] == {"role": "system", "content": "You are Gavel."}
    assert p["options"] == {"temperature": 0.6, "seed": 7, "num_ctx": 16384, "num_predict": 4096}
    assert p["tools"][0] == {
        "type": "function",
        "function": {"name": "word_count", "description": "Count words", "parameters": SCHEMA},
    }
    assert p["messages"][2] == {
        "role": "assistant",
        "content": "ok",
        "tool_calls": [{"function": {"name": "word_count", "arguments": {"text": "a b"}}}],
    }
    assert p["messages"][3] == {"role": "tool", "content": "2", "tool_name": "word_count"}


def test_payload_parse_error_call_sends_empty_args():
    a = _adapter(_ok({}))
    bad = ToolCallReq(id="call_0", name="word_count", args=None, raw_args="{x", parse_error="bad")
    p = a.build_payload(_req((Message(role="assistant", tool_calls=(bad,)),)))
    assert p["messages"][1]["tool_calls"][0]["function"]["arguments"] == {}


async def test_response_mapping():
    body = {
        "model": "qwen3:8b",
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "word_count", "arguments": {"text": "a b"}}}],
        },
        "prompt_eval_count": 120,
        "eval_count": 30,
    }
    r = await _adapter(_ok(body)).complete(_req())
    assert r.tool_calls == (ToolCallReq(id="call_0", name="word_count", args={"text": "a b"}),)
    assert r.usage == Usage(input=120, output=30)
    assert r.stop_reason == "tool_use"
    assert r.model == "qwen3:8b"
    assert r.raw == body


async def test_end_turn_without_tool_calls():
    body = {"model": "qwen3:8b", "message": {"role": "assistant", "content": "hello"}}
    r = await _adapter(_ok(body)).complete(_req())
    assert r.text == "hello"
    assert r.stop_reason == "end_turn"
    assert r.tool_calls == ()


async def test_string_arguments_parsed():
    def body(args):
        return {"message": {"content": "", "tool_calls": [{"function": {"name": "t", "arguments": args}}]}}

    r = await _adapter(_ok(body('{"text": "x"}'))).complete(_req())
    assert r.tool_calls[0].args == {"text": "x"}
    r = await _adapter(_ok(body("{not json"))).complete(_req())
    tc = r.tool_calls[0]
    assert tc.args is None
    assert tc.parse_error
    assert tc.raw_args == "{not json"


async def test_retries_then_unavailable():
    attempts = 0

    def handler(request):
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("refused")

    with pytest.raises(ModelUnavailable) as ei:
        await _adapter(handler, backoff_s=0).complete(_req())
    assert attempts == 3
    assert "http://localhost:11434" in str(ei.value)
    assert "qwen3:8b" in str(ei.value)


async def test_model_not_found():
    attempts = 0

    def handler(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(404, json={"error": "model 'qwen3:8b' not found"})

    with pytest.raises(ModelUnavailable) as ei:
        await _adapter(handler, backoff_s=0).complete(_req())
    assert attempts == 1
    assert "ollama pull qwen3:8b" in str(ei.value)


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("GAVEL_LIVE_OLLAMA") != "1", reason="set GAVEL_LIVE_OLLAMA=1")
async def test_live_qwen3_8b():
    p = load_profile("test-frontier")
    req = ModelRequest(
        system="Answer with one word.",
        messages=(Message(role="user", text="Say hello."),),
        tools=(),
        max_tokens=256,
        seed=7,
        sampling=p.sampling,
    )
    r = await OllamaNative(p).complete(req)
    assert r.usage.output > 0


def test_ollama_maps_schema_and_think():
    p = _adapter(_ok({})).build_payload(_req().model_copy(update={"response_schema": SCHEMA, "think": True}))
    assert p["format"] == SCHEMA and p["think"] is True


def test_think_off_sent_explicitly():
    p = _adapter(_ok({})).build_payload(_req().model_copy(update={"think": False}))
    assert p["think"] is False


def test_plain_payload_has_no_format_or_think():
    p = _adapter(_ok({})).build_payload(_req())
    assert "format" not in p and "think" not in p


async def test_ollama_reads_thinking_and_length():
    body = {
        "message": {"content": "", "thinking": "x" * 9},
        "done_reason": "length",
        "prompt_eval_count": 5,
        "eval_count": 50,
    }
    r = await _adapter(_ok(body)).complete(_req())
    assert r.thinking == "x" * 9 and r.usage.thinking == 3
    assert r.stop_reason == "max_tokens"


async def test_thinking_not_double_counted():
    body = {
        "message": {"content": "a", "thinking": "y" * 800},
        "done_reason": "stop",
        "prompt_eval_count": 10,
        "eval_count": 300,
    }
    r = await _adapter(_ok(body)).complete(_req())
    assert r.usage.output == 300 and r.usage.thinking == 200
    # the token budget charges input + output only (F22); thinking is inside eval_count already
    assert r.usage.input + r.usage.output == 310
    assert r.stop_reason == "end_turn"


async def test_no_thinking_leaves_usage_thinking_none():
    r = await _adapter(_ok({"message": {"content": "a"}, "eval_count": 3})).complete(_req())
    assert r.thinking == "" and r.usage.thinking is None

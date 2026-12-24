from __future__ import annotations

import json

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
from gavel.models.openai_compat import OpenAICompat
from gavel.models.profiles import load_profile

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}


def _req(messages=None, sampling=None) -> ModelRequest:
    p = load_profile("openai-compat-local")
    return ModelRequest(
        system="You are Gavel.",
        messages=messages or (Message(role="user", text="hi"),),
        tools=(ToolSpec(name="word_count", description="Count words", input_schema=SCHEMA),),
        max_tokens=p.max_tokens,
        seed=7,
        sampling={"temperature": 0.5, "seed": 99} if sampling is None else sampling,
    )


def _adapter(handler) -> OpenAICompat:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompat(load_profile("openai-compat-local"), http_client=client)


def _body(message: dict, finish="tool_calls", usage=None) -> dict:
    body = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "local",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }
    if usage is not None:
        body["usage"] = usage
    return body


def _tc(args: str, cid="call_abc") -> dict:
    return {"id": cid, "type": "function", "function": {"name": "word_count", "arguments": args}}


def test_payload_shape():
    a = _adapter(lambda r: httpx.Response(200, json={}))
    call = ToolCallReq(id="call_0", name="word_count", args={"text": "é b"})
    req = _req(
        (
            Message(role="user", text="count"),
            Message(role="assistant", text="ok", tool_calls=(call,)),
            Message(role="tool", text="2", tool_call_id="call_0"),
        )
    )
    p = a.build_payload(req)
    assert p["model"] == "local"
    assert p["messages"][0] == {"role": "system", "content": "You are Gavel."}
    assert p["messages"][2]["tool_calls"] == [
        {
            "id": "call_0",
            "type": "function",
            "function": {"name": "word_count", "arguments": json.dumps({"text": "é b"}, ensure_ascii=False)},
        }
    ]
    assert p["messages"][3] == {"role": "tool", "tool_call_id": "call_0", "content": "2"}
    assert p["tools"][0] == {
        "type": "function",
        "function": {"name": "word_count", "description": "Count words", "parameters": SCHEMA},
    }
    assert p["seed"] == 7
    assert p["temperature"] == 0.5
    assert p["max_tokens"] == 4096


def test_assistant_tool_call_without_args_uses_raw_or_empty():
    a = _adapter(lambda r: httpx.Response(200, json={}))
    bad = ToolCallReq(id="c1", name="x", args=None, raw_args="{oops", parse_error="e")
    none = ToolCallReq(id="c2", name="x", args=None)
    p = a.build_payload(_req((Message(role="assistant", tool_calls=(bad, none)),)))
    fns = [t["function"]["arguments"] for t in p["messages"][1]["tool_calls"]]
    assert fns == ["{oops", "{}"]


async def test_complete_sends_payload_and_maps_response():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["json"] = json.loads(request.content)
        msg = {"role": "assistant", "content": None, "tool_calls": [_tc('{"text": "a b"}')]}
        usage = {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 4},
        }
        return httpx.Response(200, json=_body(msg, usage=usage))

    a = _adapter(handler)
    req = _req()
    resp = await a.complete(req)
    assert seen["path"] == "/v1/chat/completions"
    assert seen["json"] == a.build_payload(req)
    assert resp.tool_calls == (ToolCallReq(id="call_abc", name="word_count", args={"text": "a b"}),)
    assert resp.usage == Usage(input=10, output=5, cached_input=4)
    assert resp.stop_reason == "tool_use"
    assert resp.provider_request_id == "chatcmpl-1"
    assert resp.provider_blocks is None
    assert resp.raw["id"] == "chatcmpl-1"
    assert resp.text == ""


@pytest.mark.parametrize(
    "finish,expected", [("stop", "end_turn"), ("length", "max_tokens"), ("content_filter", "content_filter")]
)
async def test_stop_reason_and_missing_usage(finish, expected):
    body = _body({"role": "assistant", "content": "hello"}, finish=finish)
    a = _adapter(lambda r: httpx.Response(200, json=body))
    resp = await a.complete(_req())
    assert resp.text == "hello"
    assert resp.stop_reason == expected
    assert resp.usage == Usage(input=0, output=0, cached_input=0)


async def test_invalid_arguments_json():
    msg = {"role": "assistant", "content": None, "tool_calls": [_tc("{not json")]}
    a = _adapter(lambda r: httpx.Response(200, json=_body(msg)))
    resp = await a.complete(_req())
    tc = resp.tool_calls[0]
    assert tc.args is None
    assert tc.raw_args == "{not json"
    assert tc.parse_error


async def test_connection_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    a = _adapter(handler)
    with pytest.raises(ModelUnavailable) as ei:
        await a.complete(_req())
    assert "localhost:8080" in str(ei.value)
    assert "local" in str(ei.value)


async def test_not_found():
    a = _adapter(lambda r: httpx.Response(404, json={"error": {"message": "nope"}}))
    with pytest.raises(ModelUnavailable):
        await a.complete(_req())


def test_openai_compat_response_format():
    p = _adapter(lambda r: httpx.Response(200, json={})).build_payload(
        _req().model_copy(update={"response_schema": SCHEMA})
    )
    assert p["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "response", "schema": SCHEMA, "strict": True},
    }


def test_openai_compat_no_response_format_by_default():
    p = _adapter(lambda r: httpx.Response(200, json={})).build_payload(_req())
    assert "response_format" not in p


@pytest.mark.parametrize("think", [True, False])
def test_openai_compat_refuses_think(think):
    a = _adapter(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ValueError):
        a.build_payload(_req().model_copy(update={"think": think}))


async def test_api_key_kwarg_is_sent_and_beats_env(monkeypatch):
    """M3 C2: the embedder's in-memory key goes on the request; OPENAI_API_KEY is only the fallback."""
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    seen = []

    def handler(r):
        seen.append(r.headers["authorization"])
        return httpx.Response(200, json=_body({"role": "assistant", "content": "ok"}, finish="stop"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await OpenAICompat(load_profile("openai-compat-local"), http_client=client, api_key="from-embedder").complete(_req())
    assert seen == ["Bearer from-embedder"]


def test_no_base_url_refuses():
    """Never fall back to the client library's default host: the key would go there."""
    with pytest.raises(ValueError, match="needs base_url"):
        OpenAICompat(load_profile("kimi-k2.7-code-azure"), api_key="k")


async def test_route_rides_in_the_body_but_not_in_the_payload():
    """M3 D: a provider pin chooses where the call runs; build_payload (what is asked, what replay compares) is
    unchanged."""
    seen = []

    def handler(r):
        seen.append(json.loads(r.content))
        return httpx.Response(200, json=_body({"role": "assistant", "content": "ok"}, finish="stop"))

    route = {"provider": {"only": ["deepinfra"], "allow_fallbacks": False}}
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    a = OpenAICompat(load_profile("openai-compat-local"), http_client=client, route=route)
    await a.complete(_req())
    assert seen[0]["provider"] == route["provider"] and "provider" not in a.build_payload(_req())


@pytest.mark.parametrize("retries,posts", [(0, 1), (2, 2)])
async def test_a_reply_cut_off_with_no_call_is_asked_again_and_both_are_counted(retries, posts):
    """Review C1 (moved down from Admin): all of max_tokens spent thinking is no answer; ask again, count both."""
    seen = []
    replies = [_body({"role": "assistant", "content": ""}, finish="length",
                     usage={"prompt_tokens": 10, "completion_tokens": 100, "total_tokens": 110}),
               _body({"role": "assistant", "content": None, "tool_calls": [_tc('{"text": "a"}')]},
                     usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})]

    def handler(r):
        seen.append(1)
        return httpx.Response(200, json=replies[len(seen) - 1])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await OpenAICompat(load_profile("openai-compat-local"), http_client=client,
                             cutoff_retries=retries).complete(_req())
    assert len(seen) == posts
    if retries:
        assert out.tool_calls and (out.usage.input, out.usage.output) == (20, 105)
    else:
        assert out.stop_reason == "max_tokens" and not out.tool_calls


async def test_a_rate_limit_is_waited_out_up_to_max_retries(monkeypatch):
    """2026-12-24 Kimi run: Azure's per-minute token limit (429) ended an attempt; the client waits and retries."""
    import openai
    monkeypatch.setattr(openai._base_client.AsyncAPIClient, "_calculate_retry_timeout", lambda *a, **k: 0)
    seen = []

    def handler(r):
        seen.append(1)
        if len(seen) <= 4:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "rate limit"}})
        return httpx.Response(200, json=_body({"role": "assistant", "content": "ok"}, finish="stop"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    a = OpenAICompat(load_profile("openai-compat-local"), http_client=client, max_retries=6)
    assert (await a.complete(_req())).text == "ok" and len(seen) == 5
    seen.clear()
    with pytest.raises(openai.RateLimitError):  # the default 2 retries give up after three tries
        await OpenAICompat(load_profile("openai-compat-local"), http_client=client).complete(_req())
    assert len(seen) == 3

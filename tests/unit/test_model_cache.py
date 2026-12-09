from __future__ import annotations

import json

from gavel.models.base import Message, ModelRequest, ModelResponse, ToolCallReq, Usage, request_hash
from gavel.models.cache import CachingAdapter, ModelCache
from gavel.models.profiles import load_profile, profile_hash


class FakeAdapter:
    def __init__(self, profile):
        self.profile = profile
        self.calls = 0

    def build_payload(self, req: ModelRequest) -> dict:
        return {"model": self.profile.model, "messages": [m.text for m in req.messages]}

    async def complete(self, req: ModelRequest) -> ModelResponse:
        self.calls += 1
        return ModelResponse(
            text=f"answer {self.calls}",
            tool_calls=(ToolCallReq(id="tc_1", name="word_count", args={"text": "a b"}),),
            usage=Usage(input=3, output=5, cached_input=0),
            latency_ms=12,
            provider_request_id="req_1",
            stop_reason="end_turn",
            model=self.profile.model,
            provider_blocks=[{"type": "text", "text": "answer"}],
            raw={"id": "req_1", "ok": True},
        )


def _req(text: str = "hi") -> ModelRequest:
    p = load_profile("claude-opus")
    return ModelRequest(
        system="You are Gavel.",
        messages=(Message(role="user", text=text),),
        tools=(),
        max_tokens=p.max_tokens,
        seed=7,
        sampling={},
    )


def _key(req: ModelRequest, profile) -> str:
    return request_hash(req) + ":" + profile_hash(profile)


async def test_miss_then_hit(tmp_path):
    inner = FakeAdapter(load_profile("claude-opus"))
    adapter = CachingAdapter(inner, ModelCache(tmp_path))

    first = await adapter.complete(_req())
    second = await adapter.complete(_req())

    assert inner.calls == 1
    assert second == first


async def test_profile_change_misses(tmp_path):
    base = load_profile("claude-opus")
    inner = FakeAdapter(base)
    cache = ModelCache(tmp_path)
    await CachingAdapter(inner, cache).complete(_req())

    changed = base.model_copy(update={"token_budget": base.token_budget + 1})
    inner2 = FakeAdapter(changed)
    await CachingAdapter(inner2, cache).complete(_req())

    assert inner.calls == 1
    assert inner2.calls == 1


async def test_file_is_utf8_json(tmp_path):
    profile = load_profile("claude-opus")
    inner = FakeAdapter(profile)
    adapter = CachingAdapter(inner, ModelCache(tmp_path))
    req = _req("héllo wörld")

    resp = await adapter.complete(req)

    key = _key(req, profile)
    # ':' is illegal in Windows file names, so the file name uses '_' in its place.
    path = tmp_path / key[:2] / (key.replace(":", "_") + ".json")
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == resp.model_dump(mode="json")
    assert ModelResponse.model_validate(data) == resp


async def test_corrupt_file_is_miss_and_overwritten(tmp_path):
    profile = load_profile("claude-opus")
    inner = FakeAdapter(profile)
    adapter = CachingAdapter(inner, ModelCache(tmp_path))
    req = _req()
    key = _key(req, profile)
    path = tmp_path / key[:2] / (key.replace(":", "_") + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    resp = await adapter.complete(req)

    assert inner.calls == 1
    assert json.loads(path.read_text(encoding="utf-8")) == resp.model_dump(mode="json")


def test_adapter_exposes_inner_profile_and_payload(tmp_path):
    profile = load_profile("claude-opus")
    inner = FakeAdapter(profile)
    adapter = CachingAdapter(inner, ModelCache(tmp_path))

    assert adapter.profile is profile
    assert adapter.build_payload(_req("x")) == inner.build_payload(_req("x"))

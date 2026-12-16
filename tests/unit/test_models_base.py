import pytest
from pydantic import ValidationError

from gavel.models.base import Message, ModelRequest, ToolSpec, request_hash
from gavel.models.profiles import ModelProfile, load_profile, profile_hash


def _req(seed=7):
    return ModelRequest(
        system="sys",
        messages=(Message(role="user", text="hi"),),
        tools=(ToolSpec(name="word_count", description="d", input_schema={"type": "object"}),),
        max_tokens=100,
        seed=seed,
        sampling={"temperature": 0.6},
    )


def test_request_hash_stable():
    assert request_hash(_req()) == request_hash(_req())
    assert request_hash(_req(seed=7)) != request_hash(_req(seed=8))


def test_load_profiles():
    for name in ("qwen3-8b", "qwen3-4b", "claude-opus", "openai-compat-local"):
        p = load_profile(name)
        assert isinstance(p, ModelProfile)
        assert p.name == name
        assert len(profile_hash(p)) == 64
    opus = load_profile("claude-opus")
    assert opus.sampling == {}
    assert opus.fallbacks == "default"
    q = load_profile("qwen3-8b")
    assert q.model == "qwen3:8b" and q.num_ctx == 16384 and q.sampling == {"temperature": 0.6, "seed": 7}
    assert load_profile("qwen3-4b").model == "qwen3:4b"


def test_message_is_frozen():
    m = Message(role="user", text="hi")
    with pytest.raises(ValidationError):
        m.text = "x"


# P3: M4b-1's request hash and dump, captured before M6 added fields.
HASH_AT_M4B1 = "8e8d8c4d3038d8512b5f875e733175157a2b7235a3cce3e53864685cae40a269"


def test_request_hash_and_dump_unchanged_at_m4b1():
    r = _req(seed=7)
    assert request_hash(r) == HASH_AT_M4B1
    dump = r.model_dump(mode="json")
    assert dump["response_schema"] is None
    assert not {"phase", "part", "think"} & dump.keys()


def test_new_request_fields_appear_only_when_set():
    r = _req().model_copy(update={"phase": "pick", "think": False})
    dump = r.model_dump(mode="json")
    assert dump["phase"] == "pick" and dump["think"] is False and "part" not in dump
    assert request_hash(r) != HASH_AT_M4B1


def test_response_and_usage_drop_empty_thinking():
    from gavel.models.base import ModelResponse, Usage

    u = Usage(input=1, output=2)
    assert "thinking" not in u.model_dump(mode="json")
    assert Usage(input=1, output=2, thinking=0).model_dump(mode="json")["thinking"] == 0
    resp = ModelResponse(
        text="", tool_calls=(), usage=u, latency_ms=0, provider_request_id=None,
        stop_reason="end_turn", model="m", provider_blocks=None, raw={},
    )
    assert "thinking" not in resp.model_dump(mode="json")
    assert resp.model_copy(update={"thinking": "hm"}).model_dump(mode="json")["thinking"] == "hm"

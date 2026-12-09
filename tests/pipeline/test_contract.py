import dataclasses
import itertools

import pytest

from gavel.core.canon import sha256_hex
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    SEVERITY,
    Allow,
    Deny,
    Escalate,
    Gate,
    Halt,
    Hook,
    InterceptContext,
    Kind,
    Observer,
    Principal,
    Retry,
    Substitute,
    ToolCall,
    Transform,
    Warn,
    Wrap,
    merge,
)
from gavel.models.base import ToolCallReq
from gavel.tools.manifest import ToolManifest


def _make(cls):
    return {
        Allow: lambda: Allow(),
        Warn: lambda: Warn(finding=None, note="n"),
        Deny: lambda: Deny(reason="r"),
        Escalate: lambda: Escalate(reason="r"),
        Transform: lambda: Transform(patch=[], reason="r"),
        Substitute: lambda: Substitute(result={}, reason="r"),
        Retry: lambda: Retry(reason="r"),
        Halt: lambda: Halt(reason="r"),
    }[cls]()


def test_severity_order():
    order = [Halt, Deny, Escalate, Substitute, Transform, Retry, Warn, Allow]
    assert [SEVERITY[c] for c in order] == sorted(SEVERITY.values(), reverse=True)
    assert len(set(SEVERITY.values())) == 8


@pytest.mark.parametrize("a,b", list(itertools.combinations(SEVERITY, 2)))
def test_merge_order(a, b):
    hi, lo = (a, b) if SEVERITY[a] > SEVERITY[b] else (b, a)
    assert type(merge([_make(lo), _make(hi)])) is hi
    assert type(merge([_make(hi), _make(lo)])) is hi


def test_merge_tie_first_wins():
    first, second = Deny(reason="a"), Deny(reason="b")
    assert merge([first, second]) is first


def test_abstain_is_not_approval():
    assert merge([None, None]) == Allow()
    assert merge([]) == Allow()
    d = Deny(reason="no")
    assert merge([None, d]) is d


def test_deny_model_message_defaults_to_reason():
    assert Deny(reason="x").model_message == "x"
    assert Deny(reason="x", model_message="y").model_message == "y"


def test_tool_call_from_req():
    m = ToolManifest(tool="word_count", server="toy", risk="read", model_visible=True, category="text")
    tc = ToolCall.from_req(ToolCallReq(id="c1", name="word_count", args={"text": "a b"}), m)
    assert tc.args_hash == sha256_hex({"text": "a b"})
    assert tc.intent_key == "" and tc.manifest is m


def test_frozen():
    p = Principal(user="u", host="h", elevation="standard", session_id="s")
    ctx = InterceptContext(
        hook=Hook.PRE_TOOL_CALL, run_id="r", step_id=None, seq=0, mode="live",
        principal=p, actor="a", on_behalf_of="u",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.seq = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        Allow().x = 1


def test_tool_call_server_and_deepcopy():
    m = ToolManifest(tool="t", server="srv", risk="read", model_visible=True, category="c")
    args = {"a": {"b": [1]}}
    tc = ToolCall.from_req(ToolCallReq(id="c", name="t", args=args), m)
    assert tc.server == "srv"
    args["a"]["b"].append(2)
    assert tc.args == {"a": {"b": [1]}}


def test_merge_invalid_verdict_raises():
    with pytest.raises(TypeError, match="invalid verdict"):
        merge([Allow(), "deny"])


def test_values_and_defaults():
    assert Hook.TOOLS_LIST == "gavel.tools_list" and Hook.PRE_TOOL_CALL == "pre_tool_call"
    assert Kind.TRANSFORM == "transform"
    r = Retry(reason="x")
    assert (r.after_s, r.max_attempts) == (0.0, 1)
    t = Transform(patch=[], reason="x")
    assert t.semantic is False and t.target == "args"
    assert DEFAULT_TIMEOUT_S == 5.0
    assert Allow.__dataclass_fields__ == {}
    assert Escalate(reason="x").card is None
    for proto in (Gate, Wrap, Observer):
        assert getattr(proto, "_is_runtime_protocol", False)

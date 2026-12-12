from __future__ import annotations

from gavel.core.events import EventLog
from gavel.core.render import RENDER_POLICY, SYSTEM_PROMPT_PATH, load_system_prompt, render
from gavel.models.base import ToolSpec
from gavel.models.profiles import load_profile

PROFILE = load_profile("claude-opus")
TOOLS = [ToolSpec(name="word_count", description="Count words", input_schema={"type": "object"})]


def _build(tmp_path, task="count words", tool_text="3", blocks=None, run_id=None):
    log = EventLog.create(tmp_path, run_id)
    log.append("input.received", {"text": task}, actor="harness", on_behalf_of="user")
    resp_blob = log.blobs.put_json({"provider_blocks": blocks})
    log.append(
        "model.response",
        {
            "provider": "anthropic",
            "model": "m",
            "stop_reason": "tool_use",
            "usage": {"input": 1, "output": 1, "cached_input": 0},
            "latency_ms": 5,
            "text": "calling",
            "tool_calls": [
                {"id": "c1", "name": "word_count", "args": {"text": "a b c"}, "raw_args": None, "parse_error": None}
            ],
        },
        actor="model:m",
        on_behalf_of="user",
        blobs={"response": resp_blob},
    )
    log.append(
        "tool.result",
        {"call_id": "c1", "name": "word_count", "text": tool_text, "is_error": False},
        actor="server:toy",
        on_behalf_of="user",
    )
    return log


def test_pure_and_deterministic(tmp_path):
    a = _build(tmp_path / "a", run_id="A" * 26)
    b = _build(tmp_path / "b", run_id="B" * 26)
    r1 = render(a.events, PROFILE, TOOLS, a.blobs)
    r2 = render(a.events, PROFILE, TOOLS, a.blobs)
    r3 = render(b.events, PROFILE, TOOLS, b.blobs)
    from gavel.models.base import request_hash

    assert request_hash(r1.request) == request_hash(r2.request) == request_hash(r3.request)
    assert r1.message_hashes == r3.message_hashes
    assert r1.render_policy == "v2" == RENDER_POLICY


def test_order(tmp_path):
    log = _build(tmp_path)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    assert r.request.system == load_system_prompt()[0]
    assert [m.role for m in r.request.messages] == ["user", "assistant", "tool"]
    assert r.request.messages[1].tool_calls[0].id == "c1"
    assert r.request.messages[2].tool_call_id == "c1"
    assert len(r.message_hashes) == 3


def test_pinned_task_verbatim(tmp_path):
    task = "Stop 'Spooler'  café"
    log = _build(tmp_path, task=task)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    assert r.request.messages[0].text == task


def test_provider_blocks_carried(tmp_path):
    blocks = [{"type": "thinking", "thinking": "hmm", "signature": "sig"}]
    log = _build(tmp_path, blocks=blocks)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    assert r.request.messages[1].provider_blocks == blocks
    assert r.request.messages[1].provider == "anthropic"


def test_non_ascii(tmp_path):
    text = "Dienst „Druckwarteschlange“ 日本"
    log = _build(tmp_path, tool_text=text)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    assert r.request.messages[2].text == text


def test_system_prompt_has_no_crlf():
    raw = SYSTEM_PROMPT_PATH.read_bytes()
    assert b"\r" not in raw


def _two_calls_with_receipt(tmp_path, late=False):
    """step-1: the model calls c1 and c2; c1's receipt is written during the batch, before the loop's results.
    late: c2 errored but was verified afterwards, and it also changed one dependent."""
    log = EventLog.create(tmp_path, None)
    log.append("input.received", {"text": "t"}, actor="harness", on_behalf_of="user")
    calls = [{"id": c, "name": "word_count", "args": {"text": "a"}, "raw_args": None, "parse_error": None}
             for c in ("c1", "c2")]
    log.append(
        "model.response",
        {"provider": "anthropic", "model": "m", "stop_reason": "tool_use", "usage": {"input": 1, "output": 1,
         "cached_input": 0}, "latency_ms": 5, "text": "", "tool_calls": calls},
        actor="model:m", on_behalf_of="user", step_id="step-1", blobs={"response": log.blobs.put_json({})},
    )
    receipt = {"gavel_receipt": {"call": "word_count#c1", "outcome": "mismatch", "state_check": "café"}}
    log.append("receipt.emitted", {"call_id": "c1", "receipt": receipt}, actor="harness", on_behalf_of="user",
               step_id="step-1")
    if late:
        log.append("verification.completed", {
            "call_id": "c2", "outcome": "verified", "certainty": "exact",
            "effects": [{"resource": "service:Spooler", "field": "status", "equals": "Stopped"}],
            "also_changed": [{"resource": "service:Fax", "field": "status", "from": "Running", "to": "Stopped"}],
        }, actor="harness", on_behalf_of="user", step_id="step-1")
    for c in ("c1", "c2"):
        extra = {"is_error": True, "verification": "verified"} if late and c == "c2" else {}
        log.append("tool.result", {"call_id": c, "name": "word_count", "text": f"r-{c}", "is_error": False,
                                   "purpose": "model_call", **extra},
                   actor="server:toy", on_behalf_of="user", step_id="step-1")
    return log, receipt


def test_receipt_rendered_as_new_user_turn_after_tool_result(tmp_path):
    import json

    log, receipt = _two_calls_with_receipt(tmp_path)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    msgs = r.request.messages
    assert [m.role for m in msgs] == ["user", "assistant", "tool", "tool", "user"]
    assert [m.text for m in msgs[2:4]] == ["r-c1", "r-c2"]  # the raw tool results are kept, in order
    assert msgs[4].text == json.dumps(receipt, ensure_ascii=False) and "café" in msgs[4].text
    assert r.render_policy == "v2"


def test_render_v2_places_notes_after_receipts(tmp_path):
    import json

    log, receipt = _two_calls_with_receipt(tmp_path, late=True)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    msgs = r.request.messages
    assert [m.role for m in msgs] == ["user", "assistant", "tool", "tool", "user", "user"]
    assert msgs[4].text == json.dumps(receipt, ensure_ascii=False)
    late = ("Gavel note: your word_count call (c2) returned an error, but Gavel checked the machine afterwards and "
            "the change took effect: service:Spooler status = Stopped. It does not need to be repeated.")
    also = "Gavel note: your word_count call (c2) also changed: service:Fax status Running -> Stopped."
    assert msgs[5].text == late + "\n" + also
    assert len(r.message_hashes) == 6 and r.render_policy == "v2"


def test_render_without_facts_matches_v1_messages(tmp_path):
    import json

    log, receipt = _two_calls_with_receipt(tmp_path)
    r = render(log.events, PROFILE, TOOLS, log.blobs)
    assert [(m.role, m.text) for m in r.request.messages] == [
        ("user", "t"), ("assistant", ""), ("tool", "r-c1"), ("tool", "r-c2"),
        ("user", json.dumps(receipt, ensure_ascii=False)),
    ]

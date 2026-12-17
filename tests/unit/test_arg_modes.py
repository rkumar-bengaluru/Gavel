"""Argument modes, thinking caps and the minimal argument view as pure functions (M6 D10, Task 11)."""

from __future__ import annotations

from conftest import make_response

from gavel.core import kinds, phases
from gavel.core.events import Event
from gavel.core.render import minimal_args_view
from gavel.models.base import ToolSpec

SPEC = ToolSpec(name="word_count", description="Count words.", input_schema={"type": "object", "properties": {}})


def test_constants():
    assert (phases.PACK_MAX_TOKENS, phases.ANSWER_ROOM) == (512, 512)


def test_pack_prompt_carries_the_tool_and_the_reasoning():
    text = phases.pack_prompt(SPEC, "Count the words in 'a b'. {schema}")
    assert "word_count" in text and "Count the words in 'a b'. {schema}" in text and "{reasoning}" not in text
    assert "one JSON object" in text


def test_reason_prompt_has_schema_and_asks_for_no_json():
    text = phases.reason_prompt(SPEC)
    assert "word_count" in text and '"type": "object"' in text and "{schema}" not in text


def test_pack_and_reason_files_feed_the_prompts_hash(monkeypatch):
    base = phases.prompts_hash()
    for name in ("pack.md", "reason.md"):
        real = phases.sha256_bytes
        seen = []

        def changed(data: bytes, real=real, name=name, seen=seen) -> str:
            seen.append(data)
            return real(data + b" ") if data == (phases.PROMPTS / name).read_bytes() else real(data)

        monkeypatch.setattr(phases, "sha256_bytes", changed)
        assert phases.prompts_hash() != base and (phases.PROMPTS / name).read_bytes() in seen
        monkeypatch.undo()
    assert phases.prompts_hash() == base


def test_think_capped_needs_max_tokens_and_thinking():
    capped = make_response("", stop_reason="max_tokens").model_copy(update={"thinking": "hmm"})
    assert phases.think_capped(capped, True)
    assert not phases.think_capped(capped, False)  # a request that did not think is never capped
    assert not phases.think_capped(make_response("", stop_reason="max_tokens"), True)
    assert not phases.think_capped(make_response("x").model_copy(update={"thinking": "hmm"}), True)
    assert not phases.is_omission("single", capped, None, None, think=True)  # a capped answer is a failed parse, not an omission


def _ev(seq: int, kind: str, step: str | None, **payload) -> Event:
    return Event(v=1, run_id="r", seq=seq, ts="t", kind=kind, step_id=step, parent_seq=None, actor="a",
                 on_behalf_of="u", approval_id=None, mode="live", payload=payload, blobs={}, prev_hash="h", hash="x")


def _result(seq: int, step: str, name: str, text: str) -> Event:
    return _ev(seq, kinds.TOOL_RESULT, step, call_id="c", name=name, text=text, is_error=False, purpose="model_call")


def test_minimal_view_is_task_previous_results_and_closure_in_log_order():
    events = [
        _ev(1, kinds.INPUT_RECEIVED, None, text="the task"), _ev(2, kinds.MODEL_RESPONSE, "step-1", text="x"),
        _result(3, "step-1", "services_get", "svc"), _result(4, "step-1", "word_count", "old"),
        _result(5, "step-2", "word_count", "two"), _result(6, "step-2", "other", "noise"),
        _ev(7, kinds.BUDGET_TICK, "step-3"),
    ]
    messages, included = minimal_args_view(events, "step-3", ["services_get"])
    assert included == (3, 5, 6)  # closure's latest + the previous step's results, log order
    assert messages[0].text == "the task" and len(messages) == 4
    assert "svc" in messages[1].text and "two" in messages[2].text


def test_minimal_view_keeps_at_most_four_latest():
    events = [_ev(1, kinds.INPUT_RECEIVED, None, text="t")] + [_result(i, "step-1", f"t{i}", f"r{i}") for i in range(2, 9)]
    _, included = minimal_args_view(events, "step-2", [])
    assert included == (5, 6, 7, 8)


def test_minimal_view_without_results_is_just_the_task():
    messages, included = minimal_args_view([_ev(1, kinds.INPUT_RECEIVED, None, text="t")], "step-1", [])
    assert [m.text for m in messages] == ["t"] and included == ()


def test_phase_think_and_tokens_by_arm():
    from gavel.models.profiles import load_profile
    base = {"size_class": "small", "tool_format": "nlt_two_phase", "arg_mode": "think_then_constrain",
            "think_budget": {"selection": 1000, "arguments": 200}}
    both = load_profile("test-frontier", base | {"thinking": "both"})
    sel = load_profile("test-frontier", base | {"thinking": "selection_only"})
    off = load_profile("test-frontier", base | {"thinking": "off"})
    rows = [(both, "selection", None, True, 1512), (both, "arguments", "reason", True, 712),
            (both, "arguments", "pack", False, 512), (both, "category", None, False, both.max_tokens),
            (sel, "arguments", "reason", False, sel.max_tokens), (sel, "selection", None, True, 1512),
            (off, "selection", None, False, off.max_tokens)]
    for prof, phase, part, think, tokens in rows:
        assert (phases.phase_think(prof, phase, part), phases.phase_max_tokens(prof, phase, part)) == (think, tokens)

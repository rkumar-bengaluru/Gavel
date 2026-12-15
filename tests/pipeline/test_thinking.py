"""Argument modes, per-phase thinking with caps and answer room, and the minimal argument context in the step driver
(M6 D10, F22, Review Focus 5)."""

from __future__ import annotations

import pytest
from conftest import make_response
from fakes.arm_run import call, of_kind, record_arm

from gavel.core import kinds, phases
from gavel.core.budgets import Budgets
from gavel.models.base import Usage
from gavel.models.profiles import load_profile

SELECT_COUNT, SELECT_FINISH = "word_count: YES", "finish: YES"
ARGS_COUNT, ARGS_FINISH = '{"text": "a b"}', '{"summary": "Two words."}'
PROFILE_NAME = "qwen3-8b"
BUDGET = {"selection": 1024, "arguments": 256}


def thought(text="", thinking="I think.", stop_reason="end_turn", output=300, think_tokens=100):
    return make_response(text, stop_reason=stop_reason).model_copy(
        update={"thinking": thinking, "usage": Usage(input=10, output=output, thinking=think_tokens)})


def requests(log, kind, step="step-1"):
    return of_kind(log, kind, step)


def by_phase(adapter, phase, part=None):
    return [r for r in adapter.requests if r.phase == phase and r.part == part]


async def test_schema_constrained_sends_schema(tmp_path):
    script = [make_response(SELECT_COUNT), make_response(ARGS_COUNT), make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={"arg_mode": "schema_constrained"})
    assert result.status == "completed"
    (args, _) = by_phase(adapter, "arguments")
    assert args.response_schema is not None and "$schema" not in args.response_schema
    assert by_phase(adapter, "selection")[0].response_schema is None
    (req,) = [e for e in requests(log, kinds.MODEL_REQUEST) if e.payload["phase"] == "arguments"]
    assert req.payload["arg_mode"] == "schema_constrained"
    (proposed,) = of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    assert proposed.payload["args"] == {"text": "a b"}


async def test_think_then_constrain_two_parts(tmp_path):
    script = [make_response(SELECT_COUNT), make_response("Count a and b."), make_response(ARGS_COUNT),
              make_response(SELECT_FINISH), make_response("Say so."), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "arg_mode": "think_then_constrain", "thinking": "both", "think_budget": BUDGET})
    assert (result.status, result.final_text) == ("completed", "Two words.")
    (reason,) = by_phase(adapter, "arguments", "reason")[:1]
    (pack,) = by_phase(adapter, "arguments", "pack")[:1]
    assert reason.response_schema is None and reason.think is True and reason.max_tokens == 256 + phases.ANSWER_ROOM
    assert pack.response_schema is not None and pack.think is False and pack.max_tokens == phases.PACK_MAX_TOKENS == 512
    assert "Count a and b." in pack.messages[-1].text
    parts = [(e.payload["phase"], e.payload.get("part")) for e in requests(log, kinds.MODEL_RESPONSE)]
    assert parts == [("selection", None), ("arguments", "reason"), ("arguments", "pack")]
    for kind in (kinds.CONTEXT_RENDERED, kinds.MODEL_REQUEST):
        assert [e.payload.get("part") for e in requests(log, kind)] == [None, "reason", "pack"]


@pytest.mark.parametrize(("thinking", "expect"), [("off", {"selection": False, "arguments": False}),
                                                  ("selection_only", {"selection": True, "arguments": False}),
                                                  ("both", {"selection": True, "arguments": True})])
@pytest.mark.parametrize("arm", ["C", "D"])
async def test_think_per_phase(tmp_path, thinking, expect, arm):
    category = [make_response("text")] if arm == "D" else []
    script = [*category, make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", arm, script, extra={"thinking": thinking, "think_budget": BUDGET})
    assert result.status == "completed"
    got = {r.phase: r.think for r in adapter.requests}
    assert got["selection"] is expect["selection"] and got["arguments"] is expect["arguments"]
    if arm == "D":
        assert got["category"] is False  # sent False, never None
    assert all(r.think is not None for r in adapter.requests)
    assert {e.payload["thinking"] for e in of_kind(log, kinds.MODEL_REQUEST)} == {thinking}


async def test_pack_never_thinks_even_under_both(tmp_path):
    script = [make_response(SELECT_FINISH), make_response("Say so."), make_response(ARGS_FINISH)]
    _, _, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "arg_mode": "think_then_constrain", "thinking": "both", "think_budget": BUDGET})
    assert [(r.part, r.think) for r in adapter.requests if r.phase == "arguments"] == [("reason", True), ("pack", False)]


async def test_native_arm_thinks_in_single_under_both(tmp_path):
    script = [make_response(tool_calls=[call("finish", {"summary": "Done."})])]
    _, _, adapter = await record_arm(tmp_path / "r", "A", script, extra={"thinking": "both",
                                                                         "think_budget": {"selection": 100}})
    (req,) = adapter.requests
    assert (req.think, req.max_tokens) == (True, 100 + phases.ANSWER_ROOM)


async def test_thinking_phase_has_answer_room(tmp_path):
    """F22: think_budget.selection 1024 -> max_tokens 1536; a non-thinking phase keeps the profile's max_tokens."""
    script = [make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    _, _, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 1024}})
    sel, args = adapter.requests
    assert sel.max_tokens == 1536 and args.max_tokens == load_profile(PROFILE_NAME).max_tokens != 1536


async def test_thinking_fields_on_the_response(tmp_path):
    script = [thought(SELECT_FINISH, output=300, think_tokens=120), make_response(ARGS_FINISH)]
    _, log, _ = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 1024}})
    sel, args = requests(log, kinds.MODEL_RESPONSE)
    assert (sel.payload["think_capped"], sel.payload["thinking_tokens"], sel.payload["answer_tokens"]) == (False, 120, 180)
    assert sel.payload["thinking_tokens_estimated"] is True
    assert "think_capped" not in args.payload and "thinking_tokens" not in args.payload


async def test_thinking_not_double_counted_in_the_budget(tmp_path):
    """The selection call spends 10 + 300 tokens (250 of its output was thinking), so the 400 budget holds; counting
    the thinking again (560) would exhaust it before the arguments call."""
    script = [thought(SELECT_FINISH, output=300, think_tokens=250), make_response(ARGS_FINISH)]
    result, _, adapter = await record_arm(tmp_path / "r", "C", script, budgets=Budgets(tokens=400), extra={
        "thinking": "selection_only", "think_budget": {"selection": 1024}})
    assert result.status == "completed" and len(adapter.requests) == 2


async def test_think_capped_is_failed_parse_never_continued(tmp_path):
    """Review Focus 5: max_tokens with thinking is think_capped, a failed parse: no proposal, no arguments call, and
    the next request names the format (rule c)."""
    capped = thought(SELECT_FINISH, stop_reason="max_tokens")  # even a readable YES is not used
    script = [capped, make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 100}})
    assert result.status == "completed" and result.steps == 2
    assert [r.phase for r in adapter.requests] == ["selection", "selection", "arguments"]  # no re-ask, no arguments
    first = requests(log, kinds.MODEL_RESPONSE)[0]
    assert first.payload["think_capped"] is True and first.payload["parse"] == "failed"
    assert not of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    assert first.payload["omission"] is False
    assert adapter.requests[1].messages[-2].text == "Gavel: your last answer could not be read as lines of the form name: YES or NO."


async def test_three_capped_steps_halt_parse_failures(tmp_path):
    script = [thought("", stop_reason="max_tokens")] * 3
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 100}})
    assert (result.status, result.steps) == ("halted", 3) and len(adapter.requests) == 3
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "parse_failures"


async def test_capped_arguments_and_capped_reason_are_failed_parses(tmp_path):
    script = [make_response(SELECT_FINISH), thought(ARGS_FINISH, stop_reason="max_tokens")]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script * 3, extra={
        "thinking": "both", "think_budget": BUDGET})
    assert result.status == "halted" and not of_kind(log, kinds.TOOL_PROPOSED)
    script = [make_response(SELECT_FINISH), thought("", stop_reason="max_tokens")] * 3
    result, log, adapter = await record_arm(tmp_path / "r2", "C", script, extra={
        "arg_mode": "think_then_constrain", "thinking": "both", "think_budget": BUDGET})
    assert result.status == "halted" and not by_phase(adapter, "arguments", "pack")


async def test_capped_single_calls_are_not_used(tmp_path):
    capped = thought("", stop_reason="max_tokens").model_copy(update={"tool_calls": (call("finish", {"summary": "x"}),)})
    result, log, adapter = await record_arm(tmp_path / "r", "A", [capped] * 3, extra={
        "thinking": "both", "think_budget": {"selection": 100}})
    assert result.status == "halted" and not of_kind(log, kinds.TOOL_PROPOSED) and len(adapter.requests) == 3


async def test_phase_tokens_count_toward_budget(tmp_path):
    """tokens_used sums every phase's input + output once: with a budget of 25, two calls of 15 (selection, reason)
    reach it, so the pack call is refused."""
    script = [make_response(SELECT_FINISH), make_response("reason"), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, budgets=Budgets(tokens=25), extra={
        "arg_mode": "think_then_constrain", "thinking": "off"})
    assert result.status == "budget_exhausted" and len(adapter.requests) == 2
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "budget:tokens"


async def test_reask_inherits_the_phase_think(tmp_path):
    script = [thought("word_count: NO"), thought("word_count: NO")]
    _, _, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 100}})
    assert [(r.phase, r.think, r.max_tokens) for r in adapter.requests] == [("selection", True, 612)] * 2


async def test_minimal_context_includes_rule(tmp_path):
    """Step 2's arguments call sees the task, the schema prompt and step 1's result; step 1's closure is empty."""
    script = [make_response(SELECT_COUNT), make_response(ARGS_COUNT), make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={"arg_context": "minimal"})
    assert result.status == "completed"
    full = by_phase(adapter, "selection")[1]
    mini = by_phase(adapter, "arguments")[1]
    assert len(mini.messages) < len(full.messages) and mini.messages[0].text == "task"
    assert mini.messages[-1].text.startswith("You chose the tool finish.")
    assert not any(m.role in ("assistant", "tool") for m in mini.messages)
    (rendered,) = [e for e in requests(log, kinds.CONTEXT_RENDERED, "step-2") if e.payload["phase"] == "arguments"]
    (result_ev,) = of_kind(log, kinds.TOOL_RESULT, "step-1")
    assert rendered.payload["view"] == "minimal_args" and rendered.payload["included"] == [result_ev.seq]
    assert "word_count" in mini.messages[1].text  # the one included result, shown with its tool's name
    (sel,) = [e for e in requests(log, kinds.CONTEXT_RENDERED, "step-2") if e.payload["phase"] == "selection"]
    assert sel.payload["view"] == "full" and "included" not in sel.payload
    first = next(e for e in requests(log, kinds.CONTEXT_RENDERED, "step-1") if e.payload["phase"] == "arguments")
    assert first.payload["included"] == []


async def test_full_context_view_is_written_on_small_profiles_only(tmp_path):
    script = [make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    _, log, _ = await record_arm(tmp_path / "r", "C", script)
    assert {e.payload["view"] for e in of_kind(log, kinds.CONTEXT_RENDERED)} == {"full"}
    assert {e.payload["thinking"] for e in of_kind(log, kinds.MODEL_REQUEST)} == {"off"}


async def test_a_capped_answer_of_a_non_thinking_phase_is_parsed_like_any_other(tmp_path):
    """think_capped needs a request that thought: under selection_only the arguments phase does not think, so a
    max_tokens answer there with thinking text is parsed normally (its complete JSON is used) and not logged capped."""
    truncated = make_response(ARGS_FINISH, stop_reason="max_tokens").model_copy(update={"thinking": "hmm"})
    script = [make_response(SELECT_FINISH), truncated]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={
        "thinking": "selection_only", "think_budget": {"selection": 100}})
    assert result.status == "completed" and [r.think for r in adapter.requests] == [True, False]
    args = next(e for e in requests(log, kinds.MODEL_RESPONSE) if e.payload["phase"] == "arguments")
    assert args.payload["parse"] == "strict" and "think_capped" not in args.payload
    (proposed,) = of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    assert proposed.payload["args"] == {"summary": "Two words."}
    # and a truncated answer that does not parse is logged as the failed parse it is
    cut = make_response('{"summary": "Tw', stop_reason="max_tokens")
    _, log2, _ = await record_arm(tmp_path / "r2", "C", [make_response(SELECT_FINISH), cut] * 3, extra={
        "thinking": "selection_only", "think_budget": {"selection": 100}})
    first = next(e for e in requests(log2, kinds.MODEL_RESPONSE) if e.payload["phase"] == "arguments")
    assert first.payload["parse"] == "failed" and "think_capped" not in first.payload


@pytest.mark.parametrize("bypass", [{"arg_mode": "x"}, {"arg_context": "x"}, {"thinking": None}, {"thinking": "x"},
                                    {"tool_format": "text_fallback"}])
async def test_step_driver_fails_closed_on_a_profile_validation_never_saw(tmp_path, bypass):
    """Task 9's fail-closed test, restored for the Task 11 settings: the run ends errored before any request."""
    result, log, adapter = await record_arm(tmp_path / "r", "C", [make_response(SELECT_FINISH)], bypass=bypass)
    assert result.status == "errored" and adapter.requests == []
    assert "ValueError" in log.events[-1].payload["error"]

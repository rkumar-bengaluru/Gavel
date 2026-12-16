"""Text fallback (M6 D9, §7.3): no native tools, one tool call as JSON in the text, read as strict, recovered or failed."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_response
from fakes.arm_run import of_kind, record_arm

from gavel.core import kinds, phases
from gavel.core.exposure import order_seed, seeded_order
from gavel.replay.exact import replay_exact

FINISH = '{"tool": "finish", "args": {"summary": "Done."}}'
FB = {"tool_format": "text_fallback", "seed": 7}


async def run_fb(tmp_path, script, arm="A", run_id="r", **extra):
    return await record_arm(tmp_path / run_id, arm, script, extra=FB | extra)


async def test_fallback_request_carries_no_tools_and_the_prompt(tmp_path):
    result, log, adapter = await run_fb(tmp_path, [make_response(FINISH)])
    assert (result.status, result.final_text) == ("completed", "Done.")
    (req,) = adapter.requests
    assert req.tools == () and req.phase == "single"
    assert "finish" in req.messages[-1].text and req.messages[-1].role == "user"
    (resp,) = of_kind(log, kinds.MODEL_RESPONSE)
    assert resp.payload["parse"] == "strict" and resp.payload["omission"] is False
    (proposed,) = of_kind(log, kinds.TOOL_PROPOSED)
    assert proposed.payload["name"] == "finish" and proposed.payload["args"] == {"summary": "Done."}


async def test_recovered_parse_is_logged_apart(tmp_path):
    text = f"Sure, here it is:\n```json\n{FINISH}\n```"
    result, log, _ = await run_fb(tmp_path, [make_response(text)])
    assert result.status == "completed"
    assert of_kind(log, kinds.MODEL_RESPONSE)[0].payload["parse"] == "recovered"


async def test_recovered_call_goes_through_argvalidate(tmp_path):
    """A recovered call with a bad argument is denied by arg_validate like a native one: no parser shortcut."""
    bad = '```json\n{"tool": "word_count", "args": {"text": 5}}\n```'
    script = [make_response(bad), make_response(FINISH)]
    result, log, _ = await run_fb(tmp_path, script)
    assert result.status == "completed"
    assert of_kind(log, kinds.MODEL_RESPONSE)[0].payload["parse"] == "recovered"
    (first,) = of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    assert first.payload["name"] == "word_count"
    denies = [e for e in of_kind(log, kinds.DECISION_MADE, "step-1") if e.payload.get("verdict") == "Deny"]
    assert denies and denies[0].payload["interceptor"].startswith("arg_validate@")
    assert not of_kind(log, kinds.TOOL_DISPATCHED, "step-1")
    assert of_kind(log, kinds.TOOL_RESULT, "step-1")[0].payload["is_error"] is True


@pytest.mark.parametrize("text", [f"{FINISH}\n{FINISH}", f"```json\n{FINISH}\n```\nor {FINISH}", '{"tool": "finish", "args": [1]}'])
async def test_failed_parse_proposes_nothing_and_renders_the_format(tmp_path, text):
    script = [make_response(text), make_response(FINISH)]
    result, log, adapter = await run_fb(tmp_path, script)
    assert result.status == "completed" and result.steps == 2
    first = of_kind(log, kinds.MODEL_RESPONSE, "step-1")[0]
    assert first.payload["parse"] == "failed" and first.payload["omission"] is False
    assert not of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    texts = [m.text for m in adapter.requests[1].messages if m.role == "user"]
    assert "Gavel: your last answer could not be read as one fenced tool call." in texts


async def test_three_failed_fallback_parses_halt(tmp_path):
    result, log, adapter = await run_fb(tmp_path, [make_response(f"{FINISH} {FINISH}")] * 3)
    assert (result.status, result.steps) == ("halted", 3) and len(adapter.requests) == 3
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "parse_failures"


async def test_no_candidate_object_is_an_omission_reasked_once(tmp_path):
    script = [make_response("Let me think."), make_response(FINISH)]
    result, log, adapter = await run_fb(tmp_path, script)
    assert (result.status, result.final_text) == ("completed", "Done.")
    assert [r.payload["omission"] for r in of_kind(log, kinds.MODEL_RESPONSE)] == [True, False]
    assert [e.payload.get("reask") for e in of_kind(log, kinds.MODEL_REQUEST)] == [None, "omission"]
    first, second = adapter.requests
    assert second.messages[-1].text == phases.REASK and second.messages[:-1] == first.messages
    assert second.tools == () and second.phase == "single"


async def test_second_omission_completes_with_the_text(tmp_path):
    result, _, adapter = await run_fb(tmp_path, [make_response("Hmm."), make_response("Still prose.")])
    assert (result.status, result.final_text) == ("completed", "Still prose.") and len(adapter.requests) == 2


async def test_a_failed_parse_is_not_an_omission(tmp_path):
    _, log, adapter = await run_fb(tmp_path, [make_response("{not json}"), make_response(FINISH)])
    assert len(adapter.requests) == 2 and not [e for e in of_kind(log, kinds.MODEL_REQUEST) if e.payload.get("reask")]


async def test_fallback_candidates_shuffled_with_logged_seed(tmp_path):
    result, log, adapter = await run_fb(tmp_path, [make_response(FINISH)], candidate_order="seeded_shuffle")
    assert result.status == "completed"
    (ctx,) = of_kind(log, kinds.CONTEXT_RENDERED)
    ex = ctx.payload["exposure"]
    seed = ex["order_seed"]
    assert type(seed) is int and seed == order_seed(7, "step-1", "single")
    assert ex["candidate_order"] == list(seeded_order(ex["tools"], seed))
    prompt = adapter.requests[0].messages[-1].text
    placed = [prompt.index(n) for n in ex["candidate_order"]]
    assert placed == sorted(placed)


async def test_fixed_order_is_logged_as_the_exposure_order(tmp_path):
    _, log, _ = await run_fb(tmp_path, [make_response(FINISH)], candidate_order="fixed")
    ex = of_kind(log, kinds.CONTEXT_RENDERED)[0].payload["exposure"]
    assert ex["order_seed"] is None and ex["candidate_order"] == ex["tools"]


async def test_fallback_after_category_phase_and_replay(tmp_path):
    script = [make_response("services"), make_response(FINISH)]
    result, log, adapter = await run_fb(tmp_path, script, arm="B", run_id="01JREC0000000000000000000P",
                                        candidate_order="seeded_shuffle")
    assert result.status == "completed" and [r.phase for r in adapter.requests] == ["category", "single"]
    assert adapter.requests[1].tools == ()
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_think_capped_fallback_is_a_failed_parse(tmp_path):
    from gavel.models.base import Usage
    capped = make_response(FINISH, stop_reason="max_tokens").model_copy(
        update={"thinking": "hm", "usage": Usage(input=1, output=5, thinking=3)})
    script = [capped, make_response(FINISH)]
    result, log, _ = await run_fb(tmp_path, script, thinking="both", think_budget={"selection": 100, "arguments": 100})
    first = of_kind(log, kinds.MODEL_RESPONSE, "step-1")[0]
    assert first.payload["think_capped"] is True and first.payload["parse"] == "failed"
    assert not of_kind(log, kinds.TOOL_PROPOSED, "step-1") and result.steps == 2


CALL_TEXT = 'Sure:\n```json\n{"tool": "word_count", "args": {"text": "a b"}}\n```'


@pytest.mark.parametrize(("arm", "first"), [("A", []), ("B", [make_response("services")])])
async def test_next_step_history_is_one_assistant_text_then_user_results(tmp_path, arm, first):
    """R21: under every arm the model sees the text it wrote, then the result as a user message; never a `tool` message
    and never a re-rendered native call (arm B's category answer is not rendered)."""
    script = [*first, make_response(CALL_TEXT), *first, make_response(FINISH)]
    _, _, adapter = await run_fb(tmp_path, script, arm=arm)
    req = adapter.requests[-1] if arm == "A" else [r for r in adapter.requests if r.phase == "single"][-1]
    msgs = req.messages
    assert not [m for m in msgs if m.role == "tool"] and not [m for m in msgs if m.tool_calls]
    assert [(m.role, m.text) for m in msgs[:3]] == [("user", "task"), ("assistant", CALL_TEXT),
                                                    ("user", 'Gavel: result of word_count: "{\\"words\\": 2}"')]  # quoted (R23)


async def test_refusal_on_a_fallback_call_ends_the_run(tmp_path):
    result, _, adapter = await run_fb(tmp_path, [make_response("no", stop_reason="refusal")])
    assert (result.status, result.final_text) == ("refused", "no") and len(adapter.requests) == 1


async def test_failed_parse_after_reask_counts_toward_the_streak_and_does_not_complete(tmp_path):
    script = [make_response("hm"), make_response(f"{FINISH} {FINISH}")] * 3
    result, log, adapter = await run_fb(tmp_path, script)
    assert (result.status, result.steps) == ("halted", 3) and len(adapter.requests) == 6
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "parse_failures"
    assert [r.payload["omission"] for r in of_kind(log, kinds.MODEL_RESPONSE, "step-1")] == [True, False]


@pytest.mark.parametrize("bypass", [{"arg_mode": "prompt_json_validated"}, {"arg_context": "minimal"},
                                    {"thinking": "selection_only"}, {"thinking": None}])
async def test_fallback_guard_refuses_settings_it_cannot_run(tmp_path, bypass):
    result, log, adapter = await record_arm(tmp_path / "r", "A", [make_response(FINISH)], extra=FB, bypass=bypass)
    assert result.status == "errored" and adapter.requests == []
    assert "ValueError" in log.events[-1].payload["error"]

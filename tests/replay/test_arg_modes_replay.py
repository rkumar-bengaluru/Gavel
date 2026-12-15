"""Every argument mode, thinking arm and the minimal context replay exactly (M6 D10)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_response
from fakes.arm_run import record_arm

from gavel.models.base import Usage
from gavel.replay.exact import replay_exact

SELECT_COUNT, SELECT_FINISH = "word_count: YES", "finish: YES"
ARGS_COUNT, ARGS_FINISH = '{"text": "a b"}', '{"summary": "Two words."}'
BUDGET = {"selection": 1024, "arguments": 256}


def _thought(text):
    return make_response(text).model_copy(update={"thinking": "hm", "usage": Usage(input=10, output=40, thinking=9)})


CASES = {
    "schema_constrained": ({"arg_mode": "schema_constrained"}, False),
    "think_then_constrain": ({"arg_mode": "think_then_constrain", "thinking": "both", "think_budget": BUDGET}, True),
    "selection_only": ({"thinking": "selection_only", "think_budget": BUDGET}, False),
    "minimal": ({"arg_context": "minimal"}, False),
}


@pytest.mark.parametrize("case", CASES)
async def test_every_arg_mode_replays_equal(tmp_path, case):
    extra, reasons = CASES[case]
    wrap = _thought if extra.get("thinking") else make_response
    script = [wrap(SELECT_COUNT), *([wrap("reason")] if reasons else []), make_response(ARGS_COUNT),
              wrap(SELECT_FINISH), *([wrap("reason")] if reasons else []), make_response(ARGS_FINISH)]
    result, log, _ = await record_arm(tmp_path / "01JREC0000000000000000000A", "C", script, extra=extra)
    assert result.status == "completed", log.events[-1].payload
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_capped_run_replays_equal(tmp_path):
    capped = make_response("", stop_reason="max_tokens").model_copy(update={"thinking": "hm"})
    script = [capped, make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, _ = await record_arm(tmp_path / "01JREC0000000000000000000B", "C", script,
                                      extra={"thinking": "selection_only", "think_budget": BUDGET})
    assert result.status == "completed"
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff

"""Rule (b) replays exactly (M6 D11b): the description is a pure function of recorded facts, so replay re-renders the
same request; the option is recorded in context.rendered on small profiles."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_response
from fakes.arm_run import call, of_kind, record_arm

from gavel.core import kinds
from gavel.replay.exact import replay_exact

DESCRIBE = {"context_policy": {"failed_call_render": "describe"}}
BAD = call("word_count", {"text": 5})
LINE = "Gavel: your word_count call was not run: argument 'text' is missing or has the wrong type for this tool."


@pytest.mark.parametrize("option", ["echo", "describe"])
async def test_describe_run_replays_equal(tmp_path, option):
    extra = {"context_policy": {"failed_call_render": option}}
    script = [make_response(tool_calls=[BAD]), make_response(tool_calls=[call("finish", {"summary": "ok"})])]
    result, log, adapter = await record_arm(tmp_path / "r", "A", script, extra=extra)
    assert result.status == "completed"
    assert {e.payload["failed_call_render"] for e in of_kind(log, kinds.CONTEXT_RENDERED)} == {option}
    second = adapter.requests[1].messages
    if option == "describe":
        assert second[-1].text == LINE and not any(c.name == "word_count" for m in second for c in m.tool_calls)
    else:
        assert second[-1].role == "tool" and second[-1].is_error
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_describe_phased_arm_replays_equal(tmp_path):
    """Arm C (rule a renders the step's proposed calls): the failed call leaves that message too."""
    script = [make_response("word_count: YES"), make_response('{"text": 5}'),
              make_response("finish: YES"), make_response('{"summary": "x"}')]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra=DESCRIBE)
    assert result.status == "completed"
    later = adapter.requests[2].messages
    assert LINE in [m.text for m in later] and not any(m.role in ("assistant", "tool") for m in later)
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff

from __future__ import annotations

import json

import pytest
from conftest import FakeAdapter, make_response

from gavel.core.budgets import Budgets
from gavel.core.direct import DirectModelCaller, DirectToolRunner
from gavel.core.events import EventLog, verify_log
from gavel.core.loop import run
from gavel.models.base import ModelRefused, ModelUnavailable, ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import toy


@pytest.fixture
def profile():
    return load_profile("qwen3-8b")


def call(i, name="word_count", args=None, parse_error=None):
    return ToolCallReq(
        id=f"c{i}",
        name=name,
        args=args,
        raw_args=None if args is not None else "{bad",
        parse_error=parse_error,
    )


async def go(tmp_path, profile, script, budgets=None):
    log = EventLog.create(tmp_path / "run")
    adapter = FakeAdapter(profile, script)
    tools = DirectToolRunner({"word_count": (toy.WORD_COUNT, toy.word_count)}, log)
    result = await run(
        "count",
        profile=profile,
        model=DirectModelCaller(adapter, log),
        tools=tools,
        log=log,
        principal="tester",
        budgets=budgets,
    )
    return result, log, adapter


def check_log(log):
    rep = verify_log(log.run_dir / "events.jsonl")
    assert rep.status == "intact"
    assert rep.sealed


def kinds(log):
    return [e.kind for e in log.events]


async def test_completes_on_no_tool_call(tmp_path, profile):
    script = [
        make_response(tool_calls=[call(1, args={"text": "a b c"})]),
        make_response(text="3 words"),
    ]
    result, log, adapter = await go(tmp_path, profile, script)
    assert result.status == "completed"
    assert result.final_text == "3 words"
    assert result.steps == 2
    tool_msgs = [m for m in adapter.requests[1].messages if m.role == "tool"]
    assert json.loads(tool_msgs[0].text) == {"words": 3}
    res = next(e for e in log.events if e.kind == "tool.result")
    prop = next(e for e in log.events if e.kind == "tool.proposed")
    assert res.parent_seq == prop.seq
    assert res.actor == "server:toy"
    assert all(e.on_behalf_of == "tester" for e in log.events)
    assert kinds(log)[:4] == ["run.started", "prompt.pinned", "tools.listed", "input.received"]
    check_log(log)


async def test_step_budget(tmp_path, profile):
    script = [make_response(tool_calls=[call(i, args={"text": "x"})]) for i in range(10)]
    result, log, _ = await go(tmp_path, profile, script, Budgets(steps=2, tokens=10**9))
    assert result.status == "budget_exhausted"
    assert kinds(log).count("model.request") == 2
    assert log.events[-1].payload["status"] == "budget_exhausted"
    check_log(log)


async def test_unknown_tool_and_bad_args_go_back_to_model(tmp_path, profile):
    script = [
        make_response(tool_calls=[call(1, name="format_disk", args={})]),
        make_response(tool_calls=[call(2, parse_error="bad json")]),
        make_response(text="done"),
    ]
    result, log, _ = await go(tmp_path, profile, script)
    results = [e for e in log.events if e.kind == "tool.result"]
    assert [r.payload["is_error"] for r in results] == [True, True]
    assert "unknown tool 'format_disk'" in results[0].payload["text"]
    assert "could not parse arguments: bad json" in results[1].payload["text"]
    assert result.status == "completed"
    check_log(log)


async def test_three_parse_failures_halt(tmp_path, profile):
    script = [make_response(tool_calls=[call(i, parse_error="bad")]) for i in range(5)]
    result, log, _ = await go(tmp_path, profile, script)
    assert result.status == "halted"
    assert result.steps == 3
    assert log.events[-1].payload["reason"] == "parse_failures"
    check_log(log)


async def test_adapter_failure_marks_errored(tmp_path, profile):
    result, log, _ = await go(tmp_path, profile, [ModelUnavailable("down")])
    assert result.status == "errored"
    assert result.final_text is None
    last = log.events[-1]
    assert last.kind == "run.finished"
    assert last.payload["status"] == "errored"
    assert "ModelUnavailable" in last.payload["error"]
    check_log(log)


async def test_refusal(tmp_path, profile):
    result, log, _ = await go(tmp_path, profile, [make_response(text="no", stop_reason="refusal")])
    assert result.status == "refused"
    check_log(log)


async def test_model_refused_exception(tmp_path, profile):
    result, log, _ = await go(tmp_path, profile, [ModelRefused("nope")])
    assert result.status == "refused"
    check_log(log)


async def test_log_verifies_after_budget_tokens(tmp_path, profile):
    script = [make_response(tool_calls=[call(i, args={"text": "x"})]) for i in range(5)]
    result, log, _ = await go(tmp_path, profile, script, Budgets(tokens=20))
    assert result.status == "budget_exhausted"
    assert log.events[-1].payload["reason"] == "budget:tokens"
    check_log(log)


def test_word_count():
    assert toy.word_count({"text": "a  b c"}) == {"words": 3}
    assert toy.WORD_COUNT.name == "word_count"
    assert toy.WORD_COUNT.input_schema["required"] == ["text"]

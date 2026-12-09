from __future__ import annotations

import asyncio
import dataclasses

import pytest
from conftest import FakeAdapter, make_response

from gavel.core.direct import DirectModelCaller, DirectToolRunner
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import FidelityReport, ReplayDivergence, replay_exact
from gavel.tools import TOOLS


def record(run_dir):
    profile = load_profile("qwen3-8b")
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("three words")])
    result = asyncio.run(
        run(
            "count",
            profile=profile,
            model=DirectModelCaller(adapter, log),
            tools=DirectToolRunner(TOOLS, log),
            log=log,
            principal="user:t",
            extra_fingerprint={"profile_name": "qwen3-8b"},
        )
    )
    assert result.status == "completed"
    log.close()
    return run_dir


def test_replay_zero_calls(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")

    def boom(*a, **k):
        raise AssertionError("live call during replay")

    monkeypatch.setattr("gavel.models.factory.make_adapter", boom)
    monkeypatch.setattr("gavel.cli.run.make_adapter", boom, raising=False)
    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], boom))
    monkeypatch.setattr(FakeAdapter, "complete", boom)
    report = replay_exact(run_dir, tmp_path / "out")
    assert isinstance(report, FidelityReport)
    assert report.equal is True, report.first_diff
    assert report.first_diff is None
    assert report.events > 10


def test_replay_detects_render_change(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")
    from gavel.core import loop

    real = loop.render

    def changed(*a, **k):
        r = real(*a, **k)
        req = r.request.model_copy(update={"system": r.request.system + " "})
        return dataclasses.replace(r, request=req)

    monkeypatch.setattr(loop, "render", changed)
    with pytest.raises(ReplayDivergence) as ei:
        replay_exact(run_dir, tmp_path / "out")
    assert ei.value.step == 1

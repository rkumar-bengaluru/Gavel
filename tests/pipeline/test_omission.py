"""One fixed re-ask per step after an omission (M6 D9): a small model that answers in prose is asked once more with
the same call plus the reask nudge; the second prose answer ends the run as usual. Frontier is never re-asked."""

from __future__ import annotations

import asyncio

from conftest import FakeAdapter, make_response
from fakes.arm_run import call, of_kind, record_arm

from gavel.cli.main import main
from gavel.core import kinds, phases
from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact

FINISH = make_response(tool_calls=[call("finish", {"summary": "Done."})])


def _req(log, step="step-1"):
    return of_kind(log, kinds.MODEL_REQUEST, step)


async def test_omission_reasked_once_then_completed(tmp_path):
    script = [make_response("Let me think."), make_response("Still thinking.")]
    result, log, adapter = await record_arm(tmp_path / "r", "A", script)
    assert (result.status, result.final_text, result.steps) == ("completed", "Still thinking.", 1)
    assert len(adapter.requests) == 2
    resps = of_kind(log, kinds.MODEL_RESPONSE)
    assert [r.payload["omission"] for r in resps] == [True, True]
    assert ["reask" in r.payload for r in _req(log)] == [False, True]
    assert _req(log)[1].payload["reask"] == "omission"
    assert of_kind(log, kinds.CONTEXT_RENDERED)[1].payload["reask"] == "omission"
    first, second = adapter.requests
    assert second.messages[:-1] == first.messages and second.messages[-1].role == "user"
    assert second.messages[-1].text == phases.REASK
    assert second.tools == first.tools and second.phase == "single"


async def test_reask_that_calls_a_tool_goes_on(tmp_path):
    result, log, _ = await record_arm(tmp_path / "r", "A", [make_response("hm"), FINISH])
    assert (result.status, result.final_text) == ("completed", "Done.")
    assert [r.payload["omission"] for r in of_kind(log, kinds.MODEL_RESPONSE)] == [True, False]
    assert len(of_kind(log, kinds.TOOL_PROPOSED)) == 1


async def test_reask_once_per_step_not_per_run(tmp_path):
    count = make_response(tool_calls=[call("word_count", {"text": "a b"})])
    script = [make_response("hm"), count, make_response("hm"), FINISH]
    result, log, adapter = await record_arm(tmp_path / "r", "A", script)
    assert result.status == "completed" and result.steps == 2 and len(adapter.requests) == 4
    assert [e.payload.get("reask") for e in of_kind(log, kinds.MODEL_REQUEST)] == [None, "omission", None, "omission"]


async def test_omission_reask_in_arm_b_repeats_the_single_call(tmp_path):
    script = [make_response("text"), make_response("hm"), FINISH]
    result, log, adapter = await record_arm(tmp_path / "r", "B", script)
    assert result.status == "completed"
    assert [r.phase for r in adapter.requests] == ["category", "single", "single"]
    assert [e.payload.get("reask") for e in _req(log)] == [None, None, "omission"]


async def test_omission_reask_in_arm_c_uses_selection_call(tmp_path):
    script = [make_response("word_count: NO\nfinish: NO"), make_response("finish: YES"),
              make_response('{"summary": "Done."}')]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script)
    assert result.status == "completed"
    assert [r.phase for r in adapter.requests] == ["selection", "selection", "arguments"]
    first, second = adapter.requests[:2]
    assert second.messages[:-1] == first.messages and second.messages[-1].text == phases.REASK
    assert second.messages[-2].text == first.messages[-1].text  # the selection prompt, then the nudge
    resps = of_kind(log, kinds.MODEL_RESPONSE)
    assert [(r.payload["phase"], r.payload["omission"]) for r in resps[:2]] == [("selection", True), ("selection", False)]
    assert "omission" not in resps[2].payload  # arguments responses carry none
    assert [e.payload.get("reask") for e in _req(log)] == [None, "omission", None]


async def test_arm_d_second_omission_completes_without_arguments(tmp_path):
    no = make_response("word_count: NO")
    result, _, adapter = await record_arm(tmp_path / "r", "D", [make_response("text"), no, no])
    assert result.status == "completed"
    assert [r.phase for r in adapter.requests] == ["category", "selection", "selection"]


async def test_failed_selection_is_not_reasked(tmp_path):
    script = [make_response("no idea")] * 3
    result, log, adapter = await record_arm(tmp_path / "r", "C", script)
    assert result.status == "halted" and len(adapter.requests) == 3
    assert not any("reask" in e.payload for e in of_kind(log, kinds.MODEL_REQUEST))
    assert not any(r.payload.get("omission") for r in of_kind(log, kinds.MODEL_RESPONSE))


async def test_budget_stop_before_the_reask_ends_budget_exhausted(tmp_path):
    result, log, adapter = await record_arm(tmp_path / "r", "A", [make_response("hm")], budgets=Budgets(tokens=10))
    assert result.status == "budget_exhausted" and len(adapter.requests) == 1
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "budget:tokens"
    # The driver's between-calls check stopped it, not a gate: no decision follows the response, none denied.
    last = of_kind(log, kinds.MODEL_RESPONSE)[-1].seq
    assert not [e for e in of_kind(log, kinds.DECISION_MADE) if e.seq > last or e.payload["verdict"] != "Abstain"]


async def test_refusal_on_the_reask_ends_refused_without_a_third_call(tmp_path):
    script = [make_response("hm"), make_response("no", stop_reason="refusal")]
    result, _, adapter = await record_arm(tmp_path / "r", "A", script)
    assert (result.status, result.final_text, len(adapter.requests)) == ("refused", "no", 2)


async def test_arm_c_reask_run_replays_equal(tmp_path):
    script = [make_response("word_count: NO"), make_response("finish: YES"), make_response('{"summary": "Done."}')]
    result, log, _ = await record_arm(tmp_path / "01JREC0000000000000000000P", "C", script)
    assert result.status == "completed"
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


def test_frontier_never_reasked(tmp_path, monkeypatch, capsys):
    """A frontier profile that answers in prose is not re-asked: one call, and no omission, reask or phase field."""
    profile = load_profile("claude-opus")
    adapter = FakeAdapter(profile, [make_response("All done.")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: adapter)
    assert main(["run", "--profile", "claude-opus", "--runs-dir", str(tmp_path), "count"]) == 0
    capsys.readouterr()
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events = read_events(run_dir / "events.jsonl")[0]
    assert len(adapter.requests) == 1
    assert all(not ({"omission", "reask", "phase"} & set(e.payload)) for e in events)


async def test_omission_run_replays_equal(tmp_path):
    count = make_response(tool_calls=[call("word_count", {"text": "a b"})])
    script = [make_response("text"), make_response("hm"), count, make_response("text"), make_response("hm"),
              make_response("still hm")]
    result, log, _ = await record_arm(tmp_path / "01JREC0000000000000000000O", "B", script)
    assert result.status == "completed" and result.steps == 2
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff

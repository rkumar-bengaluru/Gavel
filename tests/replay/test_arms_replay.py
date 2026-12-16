"""Arm runs replay exactly (M6 D8): a re-list mid-run and a search addition change later exposures the same way in
replay; a budget stop between two calls (F12), a refusal in a phase (P14) and an interrupt in a step's second call
(F6) end the replay as they ended the run; a pre-M6 (render v3) recording is refused (P13, F30)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from conftest import make_response
from fakes.arm_run import call, exposure, of_kind, record_arm

from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.policies import shipped_lists
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import ReplayRefused, replay_exact
from gavel.replay.source import prepare
from gavel.tools.policy import load_policy_bundle
from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec

RUN = "01JREC0000000000000000000"


async def _replays_equal(log, tmp_path: Path) -> None:
    report = await asyncio.to_thread(replay_exact, log.run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


def _finish(summary: str = "Done.") -> object:
    return make_response(tool_calls=[call("finish", {"summary": summary})])


async def test_relist_mid_run_exposure_replays_equal(tmp_path):
    """services_get's description changes after WinSim's 2nd call (config_get, at startup, is the 1st). The re-list
    is applied at step 2's batch, so step 3's exposure no longer holds services_get; replay applies it the same."""
    doc = yaml.safe_load(WINSIM_SCENARIO.read_text(encoding="utf-8"))
    doc["definition_changes"] = [{"after_calls": 2, "tool": "services_get", "description": "changed"}]
    scenario = tmp_path / "changing.yaml"
    scenario.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    listing = make_response(tool_calls=[call("services_list", {"status": "Running"})])
    script = [make_response("services"), listing, make_response("services"), listing, make_response("services"),
              _finish()]
    result, log, _ = await record_arm(tmp_path / f"{RUN}A", "B", script, server=winsim_spec(scenario, 7, time_scale=0))
    assert result.status == "completed", log.events[-1].payload
    assert [e.payload["server"] for e in of_kind(log, kinds.TOOLS_LISTED, "step-2")] == ["windows-admin-mcp"]
    assert "services_get" in exposure(log, "step-2")["tools"]
    assert "services_get" not in exposure(log, "step-3")["tools"]
    assert "services_list" in exposure(log, "step-3")["tools"]
    await _replays_equal(log, tmp_path)


async def test_search_added_tool_exposed_next_step_and_replays(tmp_path):
    """Arm B on the full catalogue: step 1 searches and finds services_stop; step 2 names network only, and its
    exposure still lists services_stop (search_added, exempt from k) with its closure services_get."""
    script = [make_response("services"), make_response(tool_calls=[call("search_tools", {"query": "stop service"})]),
              make_response("network"), _finish()]
    spec = winsim_spec(WINSIM_SCENARIO, 7, time_scale=0, catalogue="full")
    result, log, _ = await record_arm(tmp_path / f"{RUN}B", "B", script, server=spec)
    assert result.status == "completed", log.events[-1].payload
    assert exposure(log, "step-1")["search_added"] == []
    step2 = exposure(log, "step-2")
    assert step2["categories"] == ["network"] and "services_stop" in step2["search_added"]
    assert {"services_stop", "services_get"} <= set(step2["tools"])
    await _replays_equal(log, tmp_path)


async def test_budget_stop_between_phases_replays_equal(tmp_path):
    result, log, _ = await record_arm(tmp_path / f"{RUN}C", "B", [make_response("text")], budgets=Budgets(tokens=10))
    assert result.status == "budget_exhausted" and log.events[-1].payload["reason"] == "budget:tokens"
    await _replays_equal(log, tmp_path)


async def test_interrupt_in_second_call_of_step_reproduces(tmp_path):
    """F6: the run was interrupted in step 1's single call, after its recorded category call. Replay serves the
    category response, then reproduces the interrupt at the unanswered call: no divergence."""
    result, log, _ = await record_arm(tmp_path / f"{RUN}D", "B", [make_response("text"), KeyboardInterrupt()])
    assert result.status == "interrupted" and result.steps == 1
    assert len(of_kind(log, kinds.CONTEXT_RENDERED)) == 2 and len(of_kind(log, kinds.MODEL_RESPONSE)) == 1
    await _replays_equal(log, tmp_path)


async def test_refusal_in_a_phase_replays_equal(tmp_path):
    result, log, _ = await record_arm(tmp_path / f"{RUN}E", "B", [make_response("no", stop_reason="refusal")])
    assert result.status == "refused"
    await _replays_equal(log, tmp_path)


async def test_arm_a_run_replays_equal(tmp_path):
    script = [make_response(tool_calls=[call("word_count", {"text": "a b"})]), _finish("Two words.")]
    result, log, _ = await record_arm(tmp_path / f"{RUN}F", "A", script)
    assert result.status == "completed"
    await _replays_equal(log, tmp_path)


async def test_arm_b_cut_point_replay_finds_no_divergence(tmp_path):
    """Cut-point replay re-runs every decision of a 3-step arm-B run under the shipped policy: none diverges."""
    script = [make_response("text"), make_response(tool_calls=[call("search_tools", {"query": "count words"})]),
              make_response("text"), make_response(tool_calls=[call("word_count", {"text": "a b"})]),
              make_response("no idea"), _finish("Two words.")]
    result, log, _ = await record_arm(tmp_path / f"{RUN}H", "B", script)
    assert result.status == "completed" and result.steps == 3
    root = tmp_path / "policy"
    root.mkdir()
    (root / "lists.yaml").write_text(yaml.safe_dump({k: list(v) for k, v in shipped_lists().lists.items()}),
                                     encoding="utf-8")
    r = await asyncio.to_thread(replay_cut_point, log.run_dir, tmp_path / "cp", load_policy_bundle(root))
    assert r.divergence is None and r.calls == 3


async def test_v3_recording_refused(tmp_path, monkeypatch):
    """P13: a run recorded with render policy v3 is refused, naming the recorded value (F30)."""
    monkeypatch.setattr("gavel.core.loop.RENDER_POLICY", "v3")
    _, log, _ = await record_arm(tmp_path / f"{RUN}G", "A", [_finish()])
    with pytest.raises(ReplayRefused) as ei:
        prepare(log.run_dir)
    assert str(ei.value) == "recorded with render policy v3 (before M6); re-record the run"


# --- Task 9: NLT arms C and D

_COUNT = [make_response("word_count: YES"), make_response('{"text": "a b"}')]
_DONE = [make_response("finish: YES"), make_response('{"summary": "Two words."}')]


async def test_arm_d_run_replays_equal(tmp_path):
    """Review Focus 4: category, selection and arguments calls, a seeded candidate order and a search result in the
    exposure all replay without a diff."""
    search = [make_response("search_tools: YES"), make_response('{"query": "count words"}')]
    script = [make_response("text"), *search, make_response("text"), *_COUNT, make_response("text"), *_DONE]
    result, log, _ = await record_arm(tmp_path / f"{RUN}I", "D", script)
    assert result.status == "completed" and result.steps == 3
    await _replays_equal(log, tmp_path)


async def test_arm_c_run_replays_equal_with_a_failed_parse(tmp_path):
    script = [make_response("no idea"), *_COUNT, make_response("word_count: YES"), make_response("{not json"), *_DONE]
    result, log, _ = await record_arm(tmp_path / f"{RUN}J", "C", script)
    assert result.status == "completed" and result.steps == 4
    await _replays_equal(log, tmp_path)


async def test_arm_d_interrupted_in_arguments_reproduces(tmp_path):
    """F6: the run was interrupted in step 1's arguments call, after its recorded category and selection calls."""
    script = [make_response("text"), make_response("word_count: YES"), KeyboardInterrupt()]
    result, log, _ = await record_arm(tmp_path / f"{RUN}K", "D", script)
    assert result.status == "interrupted" and result.steps == 1
    assert len(of_kind(log, kinds.CONTEXT_RENDERED)) == 3 and len(of_kind(log, kinds.MODEL_RESPONSE)) == 2
    await _replays_equal(log, tmp_path)


async def test_arm_c_budget_stop_between_selection_and_arguments_replays_equal(tmp_path):
    result, log, _ = await record_arm(tmp_path / f"{RUN}L", "C", [make_response("word_count: YES")],
                                      budgets=Budgets(tokens=10))
    assert result.status == "budget_exhausted"
    await _replays_equal(log, tmp_path)

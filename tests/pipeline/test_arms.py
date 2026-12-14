"""The step driver for arms A and B (M6 D8): each model call is one context.rendered + model.request + model.response
carrying its phase; arm B asks for categories first and offers the core block then the exposure; the budget is
checked between two calls of a step (F12); a refusal in any phase ends the run refused (P14); a frontier run's
events are unchanged (P2); the phase layout and prompts are hashed into the fingerprint."""

from __future__ import annotations

import shutil

import pytest
from conftest import FakeAdapter, make_response
from fakes.arm_run import call, exposure, of_kind, offered, record_arm

from gavel.cli.main import main
from gavel.core import kinds, phases
from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.core.exposure import CatalogueEntry
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile

CORE = ["escalate", "finish", "read_artifact", "grep_artifact", "search_tools", "list_category"]
M6_FIELDS = {"phase", "part", "exposure", "parse", "categories", "omission", "reask", "view"}


def _script(arm: str) -> list:
    category = [make_response("text")] if arm == "B" else []
    return [*category, make_response(tool_calls=[call("word_count", {"text": "a b"})]),
            *category, make_response(tool_calls=[call("finish", {"summary": "Two words."})])]


@pytest.mark.parametrize(("arm", "calls"), [("A", ["single"]), ("B", ["category", "single"])])
async def test_arm_phases_logged(tmp_path, arm, calls):
    result, log, adapter = await record_arm(tmp_path / "r", arm, _script(arm))
    assert (result.status, result.final_text, result.steps) == ("completed", "Two words.", 2)
    for step in ("step-1", "step-2"):
        for kind in (kinds.CONTEXT_RENDERED, kinds.MODEL_REQUEST, kinds.MODEL_RESPONSE):
            assert [e.payload["phase"] for e in of_kind(log, kind, step)] == calls
    assert [r.phase for r in adapter.requests] == calls * 2
    singles = [r for r in adapter.requests if r.phase == "single"]
    assert all(offered(r) == [*CORE, "word_count"] for r in singles)  # core first, then the exposure sorted
    assert exposure(log, "step-1")["tools"] == ["word_count"]
    if arm == "B":
        (cat,) = [e for e in of_kind(log, kinds.MODEL_RESPONSE, "step-1") if e.payload["phase"] == "category"]
        assert (cat.payload["parse"], cat.payload["categories"]) == ("strict", ["text"])
        assert exposure(log, "step-1")["phase1_answer"] == cat.seq
        assert exposure(log, "step-1")["categories"] == ["text"]
        first = adapter.requests[0]
        assert first.tools == () and first.messages[-1].role == "user"
        assert first.messages[-1].text == phases.category_prompt(["text"])
    else:
        assert exposure(log, "step-1")["phase1_answer"] is None


async def test_failed_category_parse_offers_core_and_searched(tmp_path):
    """R12: a failed category parse offers the core block, plus the groups of earlier searches (none yet here)."""
    script = [make_response("no idea"), make_response(tool_calls=[call("finish", {"summary": "Stopped."})])]
    result, log, adapter = await record_arm(tmp_path / "r", "B", script)
    assert result.status == "completed"
    (cat,) = [e for e in of_kind(log, kinds.MODEL_RESPONSE) if e.payload["phase"] == "category"]
    assert (cat.payload["parse"], cat.payload["categories"]) == ("failed", [])
    assert exposure(log, "step-1")["tools"] == [] and offered(adapter.requests[1]) == CORE


async def test_failed_category_parse_keeps_an_earlier_search(tmp_path):
    """R12 (F14): step 1 searches and finds word_count; step 2's category answer names nothing, and word_count is
    still offered after the core block."""
    script = [make_response("text"), make_response(tool_calls=[call("search_tools", {"query": "count words"})]),
              make_response("no idea"), make_response(tool_calls=[call("finish", {"summary": "Stopped."})])]
    result, log, adapter = await record_arm(tmp_path / "r", "B", script)
    assert result.status == "completed"
    step2 = exposure(log, "step-2")
    assert (step2["categories"], step2["search_added"], step2["tools"]) == ([], ["word_count"], ["word_count"])
    assert offered(adapter.requests[3]) == [*CORE, "word_count"]


async def test_exposed_tool_the_port_does_not_offer_fails_closed(tmp_path, monkeypatch):
    """The logged exposure is what is offered: a catalogue name missing from port.specs refuses the step."""
    listed = Pipeline.catalogue
    ghost = CatalogueEntry("ghost", "text", "read", (), "Ghost.", "Ghost.")
    monkeypatch.setattr(Pipeline, "catalogue", property(lambda self: (*listed.fget(self), ghost)))
    result, log, adapter = await record_arm(tmp_path / "r", "B", [make_response("text")])
    assert result.status == "errored" and len(adapter.requests) == 1
    assert log.events[-1].payload["error"] == "ValueError: exposed tools not offered by the port: ghost"


async def test_budget_checked_between_phases(tmp_path):
    """F12: the category call's tokens (15) reach the budget (10): no single call is made, and the run ends as a
    tick's budget stop does (R11)."""
    result, log, adapter = await record_arm(tmp_path / "r", "B", [make_response("text")], budgets=Budgets(tokens=10))
    assert result.status == "budget_exhausted" and len(adapter.requests) == 1
    assert log.events[-1].payload["reason"] == "budget:tokens"
    assert [e.payload["phase"] for e in of_kind(log, kinds.MODEL_RESPONSE)] == ["category"]
    assert of_kind(log, kinds.TOOL_PROPOSED) == []


async def test_last_allowed_step_makes_all_its_calls(tmp_path):
    """The step budget counts steps, not calls: the one step a steps=1 budget allows makes both of its calls."""
    script = [make_response("text"), make_response(tool_calls=[call("finish", {"summary": "Done."})])]
    result, _, adapter = await record_arm(tmp_path / "r", "B", script, budgets=Budgets(tokens=10**6, steps=1))
    assert (result.status, result.final_text, len(adapter.requests)) == ("completed", "Done.", 2)


async def test_refusal_in_a_phase_ends_refused(tmp_path):
    result, log, adapter = await record_arm(tmp_path / "r", "B", [make_response("no", stop_reason="refusal")])
    assert (result.status, result.final_text, len(adapter.requests)) == ("refused", "no", 1)
    assert log.events[-1].payload["status"] == "refused"


def test_frontier_events_unchanged(tmp_path, monkeypatch, capsys):
    """P2: a claude-opus run writes no phase, exposure or parse field, and no phase_prompts_hash or core_tools."""
    profile = load_profile("claude-opus")
    script = [make_response(tool_calls=[call("word_count", {"text": "a b"})]), make_response("two")]
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: FakeAdapter(profile, script))
    assert main(["run", "--profile", "claude-opus", "--runs-dir", str(tmp_path), "count"]) == 0
    capsys.readouterr()
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events = read_events(run_dir / "events.jsonl")[0]
    assert len([e for e in events if e.kind == kinds.MODEL_RESPONSE]) == 2
    assert all(not (M6_FIELDS & set(e.payload)) for e in events)
    # The request hashes at base 159e8df (before M6's step driver): a frontier request is byte-identical.
    assert [e.payload["request_hash"] for e in events if e.kind == kinds.MODEL_REQUEST] == [
        "b97fd224af07b84b820322f61d956982d48cdb8bfa1aa2d294c94b2dcb5c445f",
        "e731625b616e458e8def3bf1ab71bc0ccd13fd72387506d63c252b74b252bce5"]
    config = events[0].payload["fingerprint"]["config"]
    assert "phase_prompts_hash" not in config and "core_tools" not in config["port"]
    assert config["render_policy"] == "v4"


async def test_phase_layout_hashed(tmp_path, monkeypatch):
    script = [make_response(tool_calls=[call("finish", {"summary": "Done."})])]

    async def recorded_hash(name: str) -> str:
        _, log, _ = await record_arm(tmp_path / name, "A", list(script))
        return log.events[0].payload["fingerprint"]["config"]["phase_prompts_hash"]

    base = await recorded_hash("base")
    assert base == phases.prompts_hash()
    monkeypatch.setattr(phases, "PHASE_LAYOUT", {**phases.PHASE_LAYOUT, "single": {"prompt": "", "tools": "none"}})
    layout = await recorded_hash("layout")
    monkeypatch.undo()
    copy = tmp_path / "prompts"
    shutil.copytree(phases.PROMPTS, copy)
    (copy / "category.md").write_text(phases.phase_prompt("category.md") + "\nBe brief.\n", encoding="utf-8")
    monkeypatch.setattr(phases, "PROMPTS", copy)
    prompt = await recorded_hash("prompt")
    assert len({base, layout, prompt}) == 3

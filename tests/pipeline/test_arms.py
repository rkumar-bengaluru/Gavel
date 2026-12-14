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
from gavel.core.exposure import CatalogueEntry, order_seed, seeded_order
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import request_hash
from gavel.models.profiles import load_profile
from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec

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


# --- Task 9: the NLT arms C and D (selection, then arguments)

SELECT_COUNT, SELECT_FINISH = "word_count: YES", "finish: YES"
ARGS_COUNT, ARGS_FINISH = '{"text": "a b"}', '{"summary": "Two words."}'


def _nlt_script(arm: str) -> list:
    category = [make_response("text")] if arm == "D" else []
    return [*category, make_response(SELECT_COUNT), make_response(ARGS_COUNT),
            *category, make_response(SELECT_FINISH), make_response(ARGS_FINISH)]


@pytest.mark.parametrize(("arm", "calls"), [("C", ["selection", "arguments"]),
                                            ("D", ["category", "selection", "arguments"])])
async def test_arm_nlt_phases_logged(tmp_path, arm, calls):
    result, log, adapter = await record_arm(tmp_path / "r", arm, _nlt_script(arm))
    assert (result.status, result.final_text, result.steps) == ("completed", "Two words.", 2)
    for step in ("step-1", "step-2"):
        for kind in (kinds.CONTEXT_RENDERED, kinds.MODEL_REQUEST, kinds.MODEL_RESPONSE):
            assert [e.payload["phase"] for e in of_kind(log, kind, step)] == calls
    assert [r.phase for r in adapter.requests] == calls * 2
    assert all(r.tools == () for r in adapter.requests)  # PHASE_LAYOUT: no phase of an NLT arm carries tools
    assert all(r.response_schema is None for r in adapter.requests)  # prompt_json_validated: no grammar
    (sel,) = [e for e in of_kind(log, kinds.CONTEXT_RENDERED, "step-1") if e.payload["phase"] == "selection"]
    shown = sel.payload["exposure"]
    # the selection prompt lists the core block first, then the exposure in the logged order, with the logged seed
    prompt = next(r for r in adapter.requests if r.phase == "selection").messages[-1].text
    listed = [ln.split(":")[0] for ln in prompt.splitlines() if ln.split(":")[0] in {*CORE, *shown["tools"]}]
    assert listed == [*CORE, *shown["candidate_order"]]
    assert sorted(shown["candidate_order"]) == shown["tools"] and "word_count" in shown["tools"]
    assert shown["order_seed"] == order_seed(7, "step-1", "selection")
    assert shown["candidate_order"] == list(seeded_order(shown["tools"], shown["order_seed"]))
    assert shown["core_hash"] and shown["phase1_answer"] == (None if arm == "C" else
        next(e for e in of_kind(log, kinds.MODEL_RESPONSE, "step-1") if e.payload["phase"] == "category").seq)
    (proposed,) = of_kind(log, kinds.TOOL_PROPOSED, "step-1")
    assert (proposed.payload["name"], proposed.payload["args"], proposed.payload["call_id"]) == \
        ("word_count", {"text": "a b"}, "call_0")
    arg_req = next(e for e in of_kind(log, kinds.MODEL_REQUEST, "step-1") if e.payload["phase"] == "arguments")
    assert (arg_req.payload["arg_mode"], arg_req.payload["arg_context"]) == ("prompt_json_validated", "full")
    assert "You chose the tool word_count." in next(r for r in adapter.requests if r.phase == "arguments").messages[-1].text


async def test_arm_d_exposure_limits_the_candidates(tmp_path):
    """On the full WinSim catalogue arm C lists every tool and arm D only the named category's (and its closure)."""
    def shown(log):
        return next(e for e in of_kind(log, kinds.CONTEXT_RENDERED, "step-1")
                    if e.payload["phase"] == "selection").payload["exposure"]

    spec = winsim_spec(WINSIM_SCENARIO, 7, time_scale=0, catalogue="full")
    finish = [make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    _, log_c, _ = await record_arm(tmp_path / "c", "C", finish, server=spec)
    _, log_d, adapter = await record_arm(tmp_path / "d", "D", [make_response("services"), *finish], server=spec)
    d = shown(log_d)
    assert d["categories"] == ["services"] and "services_get" in d["tools"]
    assert set(d["tools"]) < set(shown(log_c)["tools"])
    left_out = min(set(shown(log_c)["tools"]) - set(d["tools"]))
    prompt = next(r for r in adapter.requests if r.phase == "selection").messages[-1].text
    assert f"\n{left_out}:" not in prompt and "\nservices_get:" in prompt


async def test_selection_tokens_and_seed_in_events(tmp_path):
    result, log, _ = await record_arm(tmp_path / "r", "C", _nlt_script("C"))
    (resp,) = [e for e in of_kind(log, kinds.MODEL_RESPONSE, "step-1") if e.payload["phase"] == "selection"]
    assert (resp.payload["parse"], resp.payload["chosen"], resp.payload["yes"]) == ("recovered", "word_count", ["word_count"])
    (args,) = [e for e in of_kind(log, kinds.MODEL_RESPONSE, "step-1") if e.payload["phase"] == "arguments"]
    assert args.payload["parse"] == "strict"
    (sel,) = [e for e in of_kind(log, kinds.CONTEXT_RENDERED, "step-1") if e.payload["phase"] == "selection"]
    shown = sel.payload["exposure"]
    assert shown["order_seed"] == order_seed(7, "step-1", "selection")
    assert shown["candidate_order"] == list(seeded_order(shown["tools"], shown["order_seed"]))
    ticks = of_kind(log, kinds.BUDGET_TICK)
    assert [t.payload["tokens_used"] for t in ticks] == [0, 30]  # both calls of step 1 counted: (10 + 5) x 2
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["status"] == "completed" and result.steps == 2


async def test_seed_changes_the_order_per_step_and_fixed_is_sorted(tmp_path):
    _, log, _ = await record_arm(tmp_path / "s", "C", _nlt_script("C"))
    orders = [next(e for e in of_kind(log, kinds.CONTEXT_RENDERED, s) if e.payload["phase"] == "selection")
              .payload["exposure"] for s in ("step-1", "step-2")]
    assert orders[0]["order_seed"] != orders[1]["order_seed"]
    _, log2, _ = await record_arm(tmp_path / "f", "C", _nlt_script("C"), extra={"candidate_order": "fixed"})
    fixed = next(e for e in of_kind(log2, kinds.CONTEXT_RENDERED, "step-1") if e.payload["phase"] == "selection").payload["exposure"]
    assert fixed["order_seed"] is None and fixed["candidate_order"] == fixed["tools"]


async def test_failed_parse_changes_next_request_fixed_order(tmp_path):
    """F13: step 1's selection cannot be read; with a fixed candidate order step 2's request would otherwise be
    byte-identical. It holds the failed-parse line before the selection prompt, so its hash differs."""
    script = [make_response("no idea"), make_response(SELECT_FINISH), make_response(ARGS_FINISH)]
    result, log, adapter = await record_arm(tmp_path / "r", "C", script, extra={"candidate_order": "fixed"})
    assert (result.status, result.steps) == ("completed", 2)
    first, second = adapter.requests[0], adapter.requests[1]
    line = "Gavel: your last answer could not be read as lines of the form name: YES or NO."
    assert (second.messages[-2].role, second.messages[-2].text) == ("user", line)
    assert second.messages[-1].text == first.messages[-1].text  # the same selection prompt after it
    assert request_hash(first) != request_hash(second)
    assert not any(m.role == "assistant" for m in second.messages)  # the failed answer itself is not echoed
    assert [e.payload["parse"] for e in of_kind(log, kinds.MODEL_RESPONSE, "step-1")] == ["failed"]


async def test_unreadable_arguments_go_on_and_three_in_a_row_halt(tmp_path):
    script = [make_response(SELECT_COUNT), make_response("{not json")] * 3
    result, log, adapter = await record_arm(tmp_path / "r", "C", script)
    assert (result.status, result.steps) == ("halted", 3)
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "parse_failures"
    assert not of_kind(log, kinds.TOOL_PROPOSED)
    assert adapter.requests[3].messages[-2].text == "Gavel: your last answer could not be read as one JSON object."


async def test_selection_without_a_yes_ends_the_run_with_the_text(tmp_path):
    """Not a parse failure: the model chose no tool. It is an omission (Task 10), re-asked once; the second NO ends."""
    result, _log, adapter = await record_arm(tmp_path / "r", "C", [make_response("word_count: NO")] * 2)
    assert (result.status, result.final_text) == ("completed", "word_count: NO") and len(adapter.requests) == 2


@pytest.mark.parametrize("extra", [{"arg_mode": "schema_constrained"}, {"arg_mode": "think_then_constrain"},
                                   {"arg_context": "minimal"},
                                   {"thinking": "selection_only", "think_budget": {"selection": 100}}])
async def test_unsupported_nlt_settings_fail_closed(tmp_path, extra):
    result, log, adapter = await record_arm(tmp_path / "r", "C", [], extra=extra)
    assert result.status == "errored" and not adapter.requests
    assert "have no step driver yet" in of_kind(log, kinds.RUN_FINISHED)[0].payload["error"]


async def test_nlt_refusal_ends_the_run_refused(tmp_path):
    result, _, _ = await record_arm(tmp_path / "r", "C", [make_response(SELECT_COUNT), make_response("no", stop_reason="refusal")])
    assert result.status == "refused"


async def test_budget_stop_between_selection_and_arguments(tmp_path):
    result, log, adapter = await record_arm(tmp_path / "r", "C", [make_response(SELECT_COUNT)], budgets=Budgets(tokens=10))
    assert result.status == "budget_exhausted" and len(adapter.requests) == 1
    assert of_kind(log, kinds.RUN_FINISHED)[0].payload["reason"] == "budget:tokens"


async def test_candidate_missing_from_the_catalogue_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(Pipeline, "catalogue", property(lambda self: []))
    result, log, adapter = await record_arm(tmp_path / "r", "C", [])
    assert result.status == "errored" and not adapter.requests
    assert "not in the port's catalogue" in of_kind(log, kinds.RUN_FINISHED)[0].payload["error"]

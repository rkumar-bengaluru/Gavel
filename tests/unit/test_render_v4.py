"""Render v4 rules (a) and (c) (M6 D11): a phased step renders as one assistant call named as the model called it;
a step whose last answer failed to parse renders as one user line naming the format; "Agent says" skips phase text
(F30)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
from conftest import make_response
from fakes import arm_overrides
from fakes.arm_run import PROFILE, call, of_kind, record_arm

from gavel.core import kinds
from gavel.core.render import FAILED_PARSE_FORMAT, render
from gavel.intercept.approvals import ApprovalMixin
from gavel.models.profiles import load_profile
from gavel.tools import local_registry

COUNT = [make_response("word_count: YES"), make_response('{"text": "a b"}')]
FINISH = [make_response("finish: YES"), make_response('{"summary": "Two words."}')]


def _render(log, arm: str):
    specs = local_registry([], artifacts=True, core=True).specs()
    return render(log.events, load_profile(PROFILE, arm_overrides(arm)), specs, log.blobs)


@pytest.mark.parametrize("arm", ["B", "C", "D"])
async def test_render_v4_phased_step_shows_one_call(tmp_path, arm):
    cat = [make_response("text")] if arm in ("B", "D") else []
    count = [make_response(tool_calls=[_call()])] if arm == "B" else COUNT
    done = [make_response(tool_calls=[_call("finish", {"summary": "Two words."})])] if arm == "B" else FINISH
    _, log, _ = await record_arm(tmp_path / "r", arm, [*cat, *count, *cat, *done])
    msgs = _render(log, arm).request.messages
    assistants = [m for m in msgs if m.role == "assistant"]
    assert len(assistants) == 2  # one per step, whatever the step's phases
    assert all(m.text == "" for m in assistants)
    assert [(c.id, c.name, c.args) for c in assistants[0].tool_calls] == \
        [("call_0" if arm != "B" else "c1", "word_count", {"text": "a b"})]
    assert not any("YES" in m.text or m.text == "text" for m in msgs)  # no phase answer is shown back
    assert [m.role for m in msgs[:3]] == ["user", "assistant", "tool"]


def _call(name="word_count", args=None):
    return call(name, args or {"text": "a b"})


async def test_render_v4_names_the_call_as_the_model_called_it(tmp_path):
    """P16: tool.proposed carries name_as_called when an alias was used; render shows that, else the tool's name."""
    _, log, _ = await record_arm(tmp_path / "r", "C", [*COUNT, *FINISH])
    events = [dataclasses.replace(e, payload={**e.payload, "name_as_called": "WordCount"})
              if e.kind == kinds.TOOL_PROPOSED and e.step_id == "step-1" else e for e in log.events]
    msgs = render(events, load_profile(PROFILE, arm_overrides("C")),
                  local_registry([], artifacts=True, core=True).specs(), log.blobs).request.messages
    assert [c.name for c in next(m for m in msgs if m.role == "assistant").tool_calls] == ["WordCount"]


@pytest.mark.parametrize(("change", "fmt"), [
    ({"phase": "category"}, "one or two category names"),
    ({"phase": "selection"}, "lines of the form name: YES or NO"),
    ({"phase": "arguments"}, "one JSON object"),
    ({"phase": "arguments", "part": "pack"}, "one JSON object"),
    ({"phase": "selection", "parse": "strict", "think_capped": True}, "lines of the form name: YES or NO"),
    ({"phase": "single"}, "one fenced tool call"),
])
async def test_render_v4_failed_parse_line_per_phase(tmp_path, change, fmt):
    _, log, _ = await record_arm(tmp_path / "r", "C", [make_response("no idea"), *FINISH])
    events = [dataclasses.replace(e, payload={**e.payload, "parse": "failed", **change})
              if e.kind == kinds.MODEL_RESPONSE and e.step_id == "step-1" else e for e in log.events]
    msgs = render(events, load_profile(PROFILE, arm_overrides("C")),
                  local_registry([], artifacts=True, core=True).specs(), log.blobs).request.messages
    assert msgs[1].role == "user" and msgs[1].text == f"Gavel: your last answer could not be read as {fmt}."
    assert set(FAILED_PARSE_FORMAT) == {"category", "selection", "arguments", "pack", "single"}


async def test_frontier_and_clean_steps_render_as_before(tmp_path):
    """A native single-phase step is still its assistant message with its text and calls (v3)."""
    _, log, _ = await record_arm(tmp_path / "r", "A", [make_response(tool_calls=[_call()]),
                                                       make_response(tool_calls=[_call("finish", {"summary": "x"})])])
    first = next(m for m in _render(log, "A").request.messages if m.role == "assistant")
    assert first.tool_calls[0].raw_args is None and first.tool_calls[0].id == "c1" and len(of_kind(log, kinds.MODEL_RESPONSE)) == 2


def _gate(events):
    return SimpleNamespace(log=SimpleNamespace(events=events))


def _resp(text, **payload):
    return SimpleNamespace(kind=kinds.MODEL_RESPONSE, payload={"text": text, **payload})


def test_agent_says_skips_phase_text():
    """F30: an arm C pick card shows no "services_stop: YES" as Agent says."""
    says = ApprovalMixin._agent_says
    assert says(_gate([_resp("services_stop: YES", phase="selection"), _resp("{}", phase="arguments")])) is None
    assert says(_gate([_resp("I will stop it."), _resp("services_stop: YES", phase="selection")])) == "I will stop it."
    assert says(_gate([_resp("fine", phase="single"), _resp("x: YES", phase="selection")])) == "fine"
    assert says(_gate([_resp("my reasoning", phase="arguments", part="reason"),
                       _resp("{}", phase="arguments", part="pack")])) == "my reasoning"
    assert says(_gate([_resp("cat", phase="category")])) is None

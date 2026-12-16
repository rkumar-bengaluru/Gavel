"""The omission detector (M6 D9): decided from one response alone, and only for the phases that need a call."""

from __future__ import annotations

import pytest
from conftest import make_response
from fakes.arm_run import call

from gavel.core import phases

CALL = [call("word_count", {"text": "a"})]
PROSE = make_response("I will count the words.")

OMISSION_CASES = [
    ("single", PROSE, None, None, True),  # prose, no call
    ("single", make_response("ok", tool_calls=CALL), None, None, False),
    ("single", make_response("", tool_calls=[call("finish", {"summary": "x"})]), None, None, False),
    ("single", make_response("no", stop_reason="refusal"), None, None, False),  # a refusal is its own outcome
    ("selection", make_response("a: NO\nb: NO"), "strict", None, True),  # every candidate NO
    ("selection", make_response("a: NO\nchatter"), "recovered", None, True),
    ("selection", make_response("a: YES\nb: NO"), "strict", "a", False),
    ("selection", make_response("I think a"), "failed", None, False),  # a failed parse is not an omission
    ("category", PROSE, "failed", None, False),
    ("arguments", PROSE, "failed", None, False),
]


@pytest.mark.parametrize(("phase", "resp", "parse", "chosen", "expect"), OMISSION_CASES)
def test_is_omission(phase, resp, parse, chosen, expect):
    assert phases.is_omission(phase, resp, parse, chosen) is expect


def test_reask_is_a_fixed_nudge_that_feeds_the_prompts_hash(monkeypatch):
    assert phases.REASK.strip() and phases.REASK == phases.phase_prompt("reask.md")
    before = phases.prompts_hash()
    real = phases.sha256_bytes
    monkeypatch.setattr(phases, "sha256_bytes", lambda b: real(b + b"x") if b.decode().startswith(phases.REASK[:20]) else real(b))
    assert phases.prompts_hash() != before

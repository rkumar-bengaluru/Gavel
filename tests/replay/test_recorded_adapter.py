"""RecordedAdapter reproduces how a run ended inside a model call (R17), keyed on the call, not the step (M6 F6): the
call of the last recorded context.rendered, unanswered, is the one the run ended in, however many calls its step
made before it."""

from __future__ import annotations

import pytest
from conftest import make_response

from gavel.core import kinds
from gavel.core.events import EventLog
from gavel.models.base import Message, ModelRefused, ModelRequest, request_hash
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayDivergence
from gavel.replay.recorded import RecordedAdapter


def _req(text: str) -> ModelRequest:
    return ModelRequest(system="s", messages=(Message(role="user", text=text),), tools=(), max_tokens=8, seed=None,
                        sampling={})


def _adapter(tmp_path, fin: dict, *, answered: int) -> RecordedAdapter:
    """Two calls in step-1 (a category call, then a single call), the first `answered` of them with a response."""
    log = EventLog.create(tmp_path / "run")
    for i, text in enumerate(("category", "single")):
        log.append(kinds.CONTEXT_RENDERED, {"request_hash": request_hash(_req(text))}, actor="harness",
                   on_behalf_of="u", step_id="step-1")
        if i < answered:
            log.append(kinds.MODEL_RESPONSE, {}, actor="model:m", on_behalf_of="u", step_id="step-1",
                       blobs={"response": log.blobs.put_json(make_response("text").model_dump(mode="json"))})
    log.append(kinds.RUN_FINISHED, {"steps": 1, **fin}, actor="harness", on_behalf_of="u")
    log.close()
    return RecordedAdapter(log.events, log.blobs, load_profile("qwen3-8b"))


@pytest.mark.parametrize(("fin", "raised"), [
    ({"status": "interrupted"}, KeyboardInterrupt),
    ({"status": "refused"}, ModelRefused),
    ({"status": "errored", "error": "ModelUnavailable: down"}, Exception),
])
async def test_second_call_of_a_step_reproduces_the_outcome(tmp_path, fin, raised):
    a = _adapter(tmp_path, fin, answered=1)
    assert (await a.complete(_req("category"))).text == "text"
    with pytest.raises(raised) as ei:
        await a.complete(_req("single"))
    assert not isinstance(ei.value, ReplayDivergence) and a.divergence is None


async def test_unanswered_last_call_of_a_completed_run_diverges(tmp_path):
    a = _adapter(tmp_path, {"status": "completed"}, answered=1)
    await a.complete(_req("category"))
    with pytest.raises(ReplayDivergence):
        await a.complete(_req("single"))


async def test_unanswered_call_with_a_later_call_diverges(tmp_path):
    a = _adapter(tmp_path, {"status": "interrupted"}, answered=0)
    with pytest.raises(ReplayDivergence):  # a later call was recorded, so the run did not end in this one
        await a.complete(_req("category"))

"""One model step of the loop (design §9.1): render, context.rendered, model.request, the port call, model.response.

Moved verbatim out of loop.py (M6 D2). It holds no gate and no dispatcher: the port does the work.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from gavel.core import kinds
from gavel.core.budgets import BudgetState
from gavel.core.events import Event, EventLog
from gavel.core.ports import GovernedPort, PipelineHalted
from gavel.core.render import render
from gavel.models.base import ModelRequest, ModelResponse, request_hash
from gavel.models.profiles import ModelProfile

if TYPE_CHECKING:
    from collections.abc import Callable


def put_blob(log: EventLog, obj: ModelRequest | ModelResponse) -> str:
    return log.blobs.put_json(obj.model_dump(mode="json"))


def record_response(emit: Callable[..., Event], log: EventLog, profile: ModelProfile, resp: ModelResponse,
                    actor: str, step_id: str, **extra) -> Event:
    return emit(
        kinds.MODEL_RESPONSE,
        {
            "provider": profile.provider,
            "model": resp.model,
            "stop_reason": resp.stop_reason,
            "usage": resp.usage.model_dump(mode="json"),
            "latency_ms": resp.latency_ms,
            "text": resp.text,
            "tool_calls": [c.model_dump(mode="json") for c in resp.tool_calls],
            **extra,
        },
        actor=actor,
        step_id=step_id,
        blobs={"response": put_blob(log, resp)},
    )


async def native_call(port: GovernedPort, log: EventLog, emit: Callable[..., Event], profile: ModelProfile,
                      step_id: str, actor: str, state: BudgetState) -> ModelResponse:
    """Render the context, record it and the request, call the port, record the response and add its tokens to
    `state`. ModelRefused propagates. When post_model_call halted, the response was produced, so it is recorded
    (and counted) before PipelineHalted(reason) is raised without it."""
    rendered = render(log.events, profile, port.specs, log.blobs, views=port.views)
    req_hash = request_hash(rendered.request)
    emit(
        kinds.CONTEXT_RENDERED,
        {
            "render_policy": rendered.render_policy,
            "message_hashes": list(rendered.message_hashes),
            "request_hash": req_hash,
        },
        step_id=step_id,
    )
    emit(
        kinds.MODEL_REQUEST,
        {"request_hash": req_hash, "provider": profile.provider, "model": profile.model},
        actor=actor,
        step_id=step_id,
        blobs={"request": put_blob(log, rendered.request)},
    )
    try:
        resp = await port(rendered.request, step_id=step_id)
    except PipelineHalted as exc:
        if exc.response is None:
            raise
        # post_model_call halted: the response was produced, so it is recorded before finishing.
        record_response(emit, log, profile, exc.response, actor, step_id)
        state.tokens_used += exc.response.usage.input + exc.response.usage.output
        raise PipelineHalted(exc.reason) from exc
    record_response(emit, log, profile, resp, actor, step_id)
    state.tokens_used += resp.usage.input + resp.usage.output
    return resp

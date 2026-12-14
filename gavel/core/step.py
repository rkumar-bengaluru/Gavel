"""One model step of the loop (design §9.1, §7.3; M6 D8): the step driver.

Every model call of a step is one context.rendered + model.request + model.response, made through the port. A
frontier profile makes one call whose events carry no M6 field. A small profile's calls each carry their `phase`
(PHASE_LAYOUT, gavel/core/phases.py): arm A one `single` call offering every tool, arm B a `category` call and then a
`single` call offering the core block and the step's exposure (gavel/core/exposure.py). Between two calls of a step
the budgets are checked again (F12). Tools are dispatched by the loop only after the step's calls, so no phase call
dispatches one. It holds no gate and no dispatcher: the port does the work.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.exposure import (
    CORE_BLOCK,
    CORE_CATEGORY,
    Exposure,
    core_hash,
    core_specs,
    expose,
    parse_categories,
    searched_names,
)
from gavel.core.phases import category_prompt
from gavel.core.ports import PipelineHalted
from gavel.core.render import render
from gavel.models.base import Message, ModelRequest, ModelResponse, ToolCallReq, request_hash

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.core.events import Event, EventLog
    from gavel.core.ports import GovernedPort
    from gavel.models.base import ToolSpec
    from gavel.models.profiles import ModelProfile


@dataclass(frozen=True)
class StepContext:
    profile: ModelProfile
    port: GovernedPort
    log: EventLog
    emit: Callable[..., Event]
    step_id: str
    state: BudgetState
    budgets: Budgets
    actor: str


@dataclass(frozen=True)
class StepOutcome:
    """What a step's model calls produced: the calls to run, the text, whether every call failed to parse, whether
    the model omitted a needed call (Task 10), the budget that stopped the step between two calls (F12), and whether
    any call of the step was refused (stop_reason refusal, P14)."""

    calls: tuple[ToolCallReq, ...]
    text: str
    parse_failed: bool
    omitted: bool
    halted: str | None = None
    refused: bool = False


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


async def model_step(sc: StepContext) -> StepOutcome:
    """The step's model calls (D8). ModelRefused propagates; so does PipelineHalted, after a response the
    post_model_call gates halted on is recorded and counted."""
    p = sc.profile
    if p.size_class != "small":  # frontier: one call, events unchanged (P2)
        rendered = render(sc.log.events, p, sc.port.specs, sc.log.blobs, views=sc.port.views)
        resp, _ = await _exchange(sc, rendered.request, rendered.message_hashes, rendered.render_policy, {}, {})
        return _native(resp)
    if p.tool_format != "native":
        raise ValueError(f"tool_format {p.tool_format} has no step driver yet")  # fail closed until Task 9
    history = [e for e in sc.log.events if e.step_id != sc.step_id]  # the steps before this one (PHASE_LAYOUT)
    specs = sc.port.specs
    answer: int | None = None
    if p.exposure == "all":
        exposure = Exposure(tuple(sorted({s.name for s in specs} - set(CORE_BLOCK))), (), (), (), ())
    else:
        catalogue = sc.port.catalogue
        known = sorted({e.category for e in catalogue} - {CORE_CATEGORY})
        parsed: list[tuple[tuple[str, ...], str]] = []

        def read(r: ModelResponse) -> dict[str, Any]:
            parsed.append(parse_categories(r.text, known))
            return {"parse": parsed[-1][1], "categories": list(parsed[-1][0])}

        resp, ev = await _phase(sc, history, "category", (), category_prompt(known), read=read)
        if resp.stop_reason == "refusal":
            return StepOutcome((), resp.text, False, False, refused=True)
        if (halt := _between_calls(sc)) is not None:
            return StepOutcome((), "", False, False, halted=halt)
        # A failed parse (no category) offers the core block and the searched groups: nothing is guessed, and the
        # escape hatch is in it (D7); what the model searched for stays offered (F14 outranks D7's wording, R12).
        exposure = expose(catalogue, parsed[-1][0], k=p.exposure_k or 0, searched=searched_names(sc.log.events, sc.step_id))
        answer = ev.seq
    by_name = {s.name: s for s in specs}
    if missing := [n for n in exposure.tools if n not in by_name]:  # the logged exposure is what is offered
        raise ValueError(f"exposed tools not offered by the port: {', '.join(missing)}")
    tools = (*core_specs(specs), *(by_name[n] for n in exposure.tools))
    shown = {"phase1_answer": answer, "categories": list(exposure.categories),
             "closure_added": list(exposure.closure_added), "search_added": list(exposure.search_added),
             "search_dropped": list(exposure.search_dropped), "tools": list(exposure.tools), "core_hash": core_hash(specs),
             "order_seed": None, "candidate_order": "fixed"}  # a native tools list is never shuffled (D7)
    resp, _ = await _phase(sc, history, "single", tools, None, exposure=shown)
    return _native(resp)


def _native(resp: ModelResponse) -> StepOutcome:
    calls = resp.tool_calls
    return StepOutcome(calls, resp.text, bool(calls) and all(c.parse_error is not None for c in calls), False,
                       refused=resp.stop_reason == "refusal")


def _between_calls(sc: StepContext) -> str | None:
    """F12: the budget a further call of this step would exceed, else None. The tick let this step start, so its own
    place in the step count stops nothing; tokens and wall time are checked as BudgetGate checks them."""
    return sc.state.exceeded(dataclasses.replace(sc.budgets, steps=sc.state.steps + 1))


async def _phase(sc: StepContext, history: Sequence[Event], phase: str, tools: Sequence[ToolSpec],
                 prompt: str | None, *, exposure: dict | None = None,
                 read: Callable[[ModelResponse], dict[str, Any]] = lambda r: {}) -> tuple[ModelResponse, Event]:
    """One phase call (PHASE_LAYOUT): the history rendered with `tools`, plus `prompt` as a trailing user message."""
    rendered = render(history, sc.profile, tools, sc.log.blobs, views=sc.port.views)
    req, hashes = rendered.request, rendered.message_hashes
    if prompt is not None:
        msg = Message(role="user", text=prompt)
        req, hashes = req.model_copy(update={"messages": (*req.messages, msg)}), (*hashes, sha256_hex(msg.model_dump(mode="json")))
    req = req.model_copy(update={"phase": phase})
    return await _exchange(sc, req, hashes, rendered.render_policy,
                           {"phase": phase, **({"exposure": exposure} if exposure is not None else {})},
                           {"phase": phase}, lambda r: {"phase": phase, **read(r)})


async def _exchange(sc: StepContext, req: ModelRequest, hashes: Sequence[str], policy: str, rendered_extra: dict,
                    request_extra: dict, read: Callable[[ModelResponse], dict[str, Any]] = lambda r: {},
                    ) -> tuple[ModelResponse, Event]:
    """Record the context and the request, call the port, record the response and add its tokens to the state.
    When post_model_call halted, the response was produced, so it is recorded (and counted) before
    PipelineHalted(reason) is raised without it."""
    req_hash = request_hash(req)
    sc.emit(kinds.CONTEXT_RENDERED,
            {"render_policy": policy, "message_hashes": list(hashes), "request_hash": req_hash, **rendered_extra},
            step_id=sc.step_id)
    sc.emit(kinds.MODEL_REQUEST,
            {"request_hash": req_hash, "provider": sc.profile.provider, "model": sc.profile.model, **request_extra},
            actor=sc.actor, step_id=sc.step_id, blobs={"request": put_blob(sc.log, req)})
    try:
        resp = await sc.port(req, step_id=sc.step_id)
    except PipelineHalted as exc:
        if exc.response is None:
            raise
        _record(sc, exc.response, read)  # post_model_call halted: the response was produced
        raise PipelineHalted(exc.reason) from exc
    return resp, _record(sc, resp, read)


def _record(sc: StepContext, resp: ModelResponse, read: Callable[[ModelResponse], dict[str, Any]]) -> Event:
    ev = record_response(sc.emit, sc.log, sc.profile, resp, sc.actor, sc.step_id, **read(resp))
    sc.state.tokens_used += resp.usage.input + resp.usage.output
    return ev

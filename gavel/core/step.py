"""One model step of the loop (design §9.1, §7.3; M6 D8): the step driver.

Every model call of a step is one context.rendered + model.request + model.response, made through the port. A
frontier profile makes one call whose events carry no M6 field. A small profile's calls each carry their `phase`
(PHASE_LAYOUT, gavel/core/phases.py): arm A one `single` call offering every tool, arm B a `category` call and then a
`single` call offering the core block and the step's exposure (gavel/core/exposure.py); arms C and D (NLT) make a
`selection` call (name: YES or NO lines over the candidates) and an `arguments` call (one JSON object) in place of
`single`, D after a `category` call, and propose the one call they produce. Between two calls of a step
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
    order_seed,
    parse_categories,
    rotated_order,
    searched_names,
    seeded_order,
)
from gavel.core.phases import (
    REASK,
    arguments_prompt,
    category_prompt,
    is_omission,
    pack_prompt,
    parse_fallback_call,
    parse_json_object,
    parse_selection,
    phase_max_tokens,
    phase_think,
    reason_prompt,
    selection_prompt,
    text_fallback_prompt,
    think_capped,
)
from gavel.core.ports import PipelineHalted
from gavel.core.render import minimal_args_view, render
from gavel.models.base import Message, ModelRequest, ModelResponse, ToolCallReq, request_hash
from gavel.models.profiles import ROTATE

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.core.events import Event, EventLog
    from gavel.core.exposure import CatalogueEntry
    from gavel.core.ports import GovernedPort
    from gavel.models.base import ToolSpec
    from gavel.models.profiles import ModelProfile


ARG_MODES = ("schema_constrained", "prompt_json_validated", "think_then_constrain")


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
    nlt, fallback = p.tool_format == "nlt_two_phase", p.tool_format == "text_fallback"
    if p.tool_format != "native" and not nlt and not fallback:
        raise ValueError(f"tool_format {p.tool_format} has no step driver")  # fail closed
    if fallback and (p.thinking not in ("off", "both") or p.arg_mode is not None or p.arg_context != "full"):
        raise ValueError(f"thinking {p.thinking}, arg_mode {p.arg_mode} and arg_context {p.arg_context} have no step "
                         "driver under text_fallback")  # fail closed
    if nlt and (p.arg_mode not in ARG_MODES or p.arg_context not in ("full", "minimal")
                or p.thinking not in ("off", "selection_only", "both")):
        raise ValueError(f"arg_mode {p.arg_mode}, arg_context {p.arg_context} and thinking {p.thinking} have no "
                         "step driver")  # fail closed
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
    if nlt:
        return await _nlt(sc, history, by_name, exposure, answer)
    if fallback:
        return await _fallback(sc, history, by_name, exposure, answer)
    tools = (*core_specs(specs), *(by_name[n] for n in exposure.tools))
    shown = {"phase1_answer": answer, "categories": list(exposure.categories),
             "closure_added": list(exposure.closure_added), "search_added": list(exposure.search_added),
             "search_dropped": list(exposure.search_dropped), "tools": list(exposure.tools), "core_hash": core_hash(specs),
             "order_seed": None, "candidate_order": "fixed"}  # a native tools list is never shuffled (D7)
    omits: list[bool] = []
    thinks = phase_think(sc.profile, "single", None)

    def read_single(r: ModelResponse) -> dict[str, Any]:
        omits.append(is_omission("single", r, None, None, think=thinks))
        return {"omission": omits[-1]}

    resp, _ = await _phase(sc, history, "single", tools, None, exposure=shown, read=read_single)
    if omits[-1]:  # one re-ask: the same call plus the nudge (D9)
        if (halt := _between_calls(sc)) is not None:
            return StepOutcome((), "", False, False, halted=halt)
        resp, _ = await _phase(sc, history, "single", tools, None, exposure=shown, read=read_single, reask=True)
    if think_capped(resp, thinks):  # D10: a capped answer is a failed parse; whatever calls it holds are not used
        return StepOutcome((), resp.text, True, False)
    return dataclasses.replace(_native(resp), omitted=omits[-1])


def _candidates(sc: StepContext, by_name: dict[str, ToolSpec], exposure: Exposure, answer: int | None, phase: str,
                ) -> tuple[tuple[str, ...], list[CatalogueEntry], dict, dict[str, CatalogueEntry]]:
    """The text candidate list of a call: the core block, then the exposure in the profile's candidate order (fixed,
    or seeded from the run seed, the step and `phase`, D7; or, in a qualify probe, `rotate:<n>:<tool>`: fixed with the
    tool, by the name the model sees, moved to position n, D16). Returns the names, their catalogue entries, the logged
    `exposure` (the order and its seed with it) and the catalogue by name. A candidate the port's catalogue lacks
    fails closed: no uncut description stands in."""
    p = sc.profile
    if p.candidate_order == "fixed":
        seed, order = None, exposure.tools
    elif p.candidate_order == "seeded_shuffle":
        seed = order_seed(p.sampling.get("seed"), sc.step_id, phase)
        order = seeded_order(exposure.tools, seed)
    elif (rot := ROTATE.fullmatch(p.candidate_order)) is not None:  # qualify's position probe (D16): fixed but one
        alias_of = {canonical: alias for alias, canonical in sc.port.aliases.items()}
        seed, order = None, rotated_order(exposure.tools, alias_of.get(rot[2], rot[2]), int(rot[1]))
    else:
        raise ValueError(f"candidate_order {p.candidate_order} has no step driver")
    listed = {e.name: e for e in sc.port.catalogue}
    names = (*(s.name for s in core_specs(tuple(by_name.values()))), *order)
    if unlisted := [n for n in names if n not in listed]:
        raise ValueError(f"candidates not in the port's catalogue: {', '.join(unlisted)}")
    shown = {"phase1_answer": answer, "categories": list(exposure.categories), "closure_added": list(exposure.closure_added),
             "search_added": list(exposure.search_added), "search_dropped": list(exposure.search_dropped),
             "tools": list(exposure.tools), "core_hash": core_hash(tuple(by_name.values())), "order_seed": seed,
             "candidate_order": list(order)}
    return names, [listed[n] for n in names], shown, listed


async def _fallback(sc: StepContext, history: Sequence[Event], by_name: dict[str, ToolSpec], exposure: Exposure,
                    answer: int | None) -> StepOutcome:
    """Text fallback after the exposure (D9): one `single` call that carries no native tools and lists the candidates
    in the prompt, shuffled as the NLT arms' are; the answer is read as one JSON tool call. A call that reads becomes
    the step's one call (ArgValidate and the gates still check it); an answer with no candidate object is an omission
    (one re-ask, then the text is the output); an unreadable one is a parse failure."""
    _, entries, shown, _ = _candidates(sc, by_name, exposure, answer, "single")
    prompt = text_fallback_prompt(entries, by_name)
    thinks = phase_think(sc.profile, "single", None)
    reads: list[tuple[tuple[str, dict] | None, str]] = []
    omits: list[bool] = []

    def read(r: ModelResponse) -> dict[str, Any]:
        reads.append((None, "failed") if think_capped(r, thinks) else parse_fallback_call(r.text))
        omits.append(is_omission("single", r, reads[-1][1], None, think=thinks, fallback=True))
        return {"parse": reads[-1][1], "omission": omits[-1]}

    resp, _ = await _phase(sc, history, "single", (), prompt, exposure=shown, read=read)
    if omits[-1]:  # one re-ask: the same call plus the nudge (D9)
        if (halt := _between_calls(sc)) is not None:
            return StepOutcome((), "", False, False, halted=halt)
        resp, _ = await _phase(sc, history, "single", (), prompt, exposure=shown, read=read, reask=True)
    if resp.stop_reason == "refusal":
        return StepOutcome((), resp.text, False, False, refused=True)
    if (call := reads[-1][0]) is not None:
        return StepOutcome((ToolCallReq(id="call_0", name=call[0], args=call[1]),), resp.text, False, False)
    return StepOutcome((), resp.text, not omits[-1], omits[-1])


async def _nlt(sc: StepContext, history: Sequence[Event], by_name: dict[str, ToolSpec], exposure: Exposure,
               answer: int | None) -> StepOutcome:
    """Arms C and D after the exposure: the selection call over the core block and the exposure in the profile's
    candidate order (fixed, or seeded from the run seed, the step and the phase, D7), then the arguments call for the
    one tool chosen. A selection or arguments answer that cannot be read proposes no call (the loop counts the parse)."""
    names, entries, shown, listed = _candidates(sc, by_name, exposure, answer, "selection")
    picked: list[tuple[str | None, tuple[str, ...], str]] = []

    omits: list[bool] = []
    thinks = phase_think(sc.profile, "selection", None)

    def read(r: ModelResponse) -> dict[str, Any]:
        picked.append((None, (), "failed") if think_capped(r, thinks) else parse_selection(r.text, names))  # D10
        omits.append(is_omission("selection", r, picked[-1][2], picked[-1][0], think=thinks))
        return {"parse": picked[-1][2], "chosen": picked[-1][0], "yes": list(picked[-1][1]), "omission": omits[-1]}

    resp, _ = await _phase(sc, history, "selection", (), selection_prompt(entries), exposure=shown, read=read)
    if omits[-1]:
        if (halt := _between_calls(sc)) is not None:  # one re-ask: the arm's own selection call plus the nudge (D9)
            return StepOutcome((), "", False, False, halted=halt)
        resp, _ = await _phase(sc, history, "selection", (), selection_prompt(entries), exposure=shown, read=read,
                               reask=True)
    chosen, _, status = picked[-1]
    if resp.stop_reason == "refusal":
        return StepOutcome((), resp.text, False, False, refused=True)
    if chosen is None:
        return StepOutcome((), resp.text, status == "failed", omits[-1])
    if (halt := _between_calls(sc)) is not None:
        return StepOutcome((), "", False, False, halted=halt)
    return await _arguments(sc, history, by_name[chosen], listed[chosen].closure)


async def _arguments(sc: StepContext, history: Sequence[Event], spec: ToolSpec, closure: Sequence[str]) -> StepOutcome:
    """The arguments call(s) for the chosen tool in the profile's `arg_mode` (D10): `prompt_json_validated` one free
    call, `schema_constrained` one call with the tool's schema as `response_schema`, `think_then_constrain` a free
    `reason` part and then a short `pack` part under the schema (think False, PACK_MAX_TOKENS). The answer is read as
    one JSON object (D9) and becomes the step's one call, which ArgValidate and the gates still check."""
    p = sc.profile
    view = minimal_args_view(sc.log.events, sc.step_id, closure, profile=p, views=sc.port.views) \
        if p.arg_context == "minimal" else None
    request = {"arg_mode": p.arg_mode, "arg_context": p.arg_context}
    schema = {k: v for k, v in spec.input_schema.items() if k != "$schema"}
    prompt, part, constrain = arguments_prompt(spec), None, p.arg_mode == "schema_constrained"
    if p.arg_mode == "think_then_constrain":
        resp, _ = await _phase(sc, history, "arguments", (), reason_prompt(spec), part="reason", view=view, request=request)
        if resp.stop_reason == "refusal":
            return StepOutcome((), resp.text, False, False, refused=True)
        if think_capped(resp, phase_think(p, "arguments", "reason")):
            return StepOutcome((), resp.text, True, False)
        if (halt := _between_calls(sc)) is not None:
            return StepOutcome((), "", False, False, halted=halt)
        prompt, part, constrain = pack_prompt(spec, resp.text), "pack", True
    args: list[tuple[dict | None, str]] = []

    def read_args(r: ModelResponse) -> dict[str, Any]:
        args.append((None, "failed") if think_capped(r, phase_think(p, "arguments", part)) else parse_json_object(r.text))
        return {"parse": args[-1][1]}

    resp, _ = await _phase(sc, history, "arguments", (), prompt, read=read_args, part=part, view=view, request=request,
                           schema=schema if constrain else None)
    if resp.stop_reason == "refusal":
        return StepOutcome((), resp.text, False, False, refused=True)
    if args[-1][0] is None:
        return StepOutcome((), resp.text, True, False)
    return StepOutcome((ToolCallReq(id="call_0", name=spec.name, args=args[-1][0]),), resp.text, False, False)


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
                 read: Callable[[ModelResponse], dict[str, Any]] = lambda r: {},
                 request: dict[str, Any] | None = None, reask: bool = False, part: str | None = None,
                 schema: dict | None = None, view: tuple[list[Message], tuple[int, ...]] | None = None,
                 ) -> tuple[ModelResponse, Event]:
    """One phase call (PHASE_LAYOUT): the history rendered with `tools` (or `view`, the minimal argument view, D10),
    plus `prompt` as a trailing user message. `reask` (D9) repeats the call of an omission: the nudge follows as one
    more trailing user message, and the context and the request record `reask: "omission"`. `part` is `reason` or
    `pack`, `schema` the request's response_schema. `think` and `max_tokens` follow the profile's thinking arm and
    are logged with it (D10, F22)."""
    p = sc.profile
    rendered = render(history, p, tools, sc.log.blobs, views=sc.port.views)
    req, hashes = rendered.request, rendered.message_hashes
    if view is not None:
        req = req.model_copy(update={"messages": tuple(view[0])})
        hashes = tuple(sha256_hex(m.model_dump(mode="json")) for m in view[0])
    for text in (prompt, REASK if reask else None):
        if text is not None:
            msg = Message(role="user", text=text)
            req, hashes = req.model_copy(update={"messages": (*req.messages, msg)}), (*hashes, sha256_hex(msg.model_dump(mode="json")))
    think = phase_think(p, phase, part)
    req = req.model_copy(update={"phase": phase, "part": part, "think": think, "response_schema": schema,
                                 "max_tokens": phase_max_tokens(p, phase, part)})
    mark = {"reask": "omission"} if reask else {}
    named = {"phase": phase, **({"part": part} if part else {})}
    shown = {"view": "full"} if view is None else {"view": "minimal_args", "included": list(view[1])}

    def answered(r: ModelResponse) -> dict[str, Any]:
        out = {**named, **read(r)}
        if think:  # F22: thinking and answer tokens apart (Ollama's thinking count is an estimate, never added to output)
            used = r.usage.thinking
            out |= {"think_capped": think_capped(r, True), "thinking_tokens": used or 0,
                    "thinking_tokens_estimated": used is not None, "answer_tokens": max(0, r.usage.output - (used or 0))}
        return out

    return await _exchange(sc, req, hashes, rendered.render_policy,
                           {**named, **shown, **({"exposure": exposure} if exposure is not None else {}), **mark,
                            "failed_call_render": p.context_policy.failed_call_render},  # D11b, small profiles only
                           {**named, "thinking": p.thinking, **(request or {}), **mark}, answered)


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

"""The ReAct loop (design §9.1). Appends every core event; ports do the work."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any, Literal

from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.fingerprint import collect_fingerprint
from gavel.core.ports import GovernedPort, PipelineHalted
from gavel.core.render import RENDER_POLICY, load_system_prompt, render
from gavel.models.base import ModelRefused, ModelRequest, ModelResponse, request_hash
from gavel.models.profiles import ModelProfile, profile_hash

Status = Literal["completed", "budget_exhausted", "halted", "errored", "refused", "interrupted"]


@dataclass(frozen=True)
class RunResult:
    status: Status
    final_text: str | None
    steps: int


async def run(
    task: str,
    *,
    profile: ModelProfile,
    port: GovernedPort,
    log: EventLog,
    principal: str,
    budgets: Budgets | None = None,
    extra_fingerprint: dict | None = None,
    mode: str = "live",
    budget_state: BudgetState | None = None,
) -> RunResult:
    # One governed object carries the gates for lifecycle, model and tools alike: no mixed wiring to refuse.
    if not isinstance(port, GovernedPort):
        raise TypeError(f"run() needs a GovernedPort, got {type(port).__name__}")
    try:
        return await _run(task, profile, port, log, principal, budgets, extra_fingerprint, mode, budget_state)
    finally:
        try:
            await port.aclose()  # after run.finished, on every exit path; a release failure keeps the result
        except Exception as exc:  # noqa: BLE001 - the log is sealed; say so on stderr, keep the result
            print(f"warning: port release failed: {type(exc).__name__}: {exc}", file=sys.stderr)


async def _run(
    task: str,
    profile: ModelProfile,
    port: GovernedPort,
    log: EventLog,
    principal: str,
    budgets: Budgets | None,
    extra_fingerprint: dict | None,
    mode: str,
    budget_state: BudgetState | None,
) -> RunResult:
    budgets = budgets or Budgets(tokens=profile.token_budget)
    state = budget_state if budget_state is not None else BudgetState()
    model_actor = f"model:{profile.model}"

    def emit(kind: str, payload: dict[str, Any], actor: str = "harness", **kw: Any):
        return log.append(kind, payload, actor=actor, on_behalf_of=principal, mode=mode, **kw)

    sealed: list[RunResult] = []  # exactly one run.finished, even if a sync after it fails

    async def done(status: Status, final: str | None = None, **extra: Any) -> RunResult:
        if not sealed:
            try:
                await port.agent_shutdown()
            except Exception as exc:  # noqa: BLE001 - the log is always sealed with run.finished
                # The run's own status and reason stand; the shutdown failure is added beside them.
                extra["shutdown_error"] = f"{type(exc).__name__}: {exc}"
        return finish(status, final, **extra)

    def finish(status: Status, final: str | None = None, **extra: Any) -> RunResult:
        if sealed:  # already sealed: report what the log says
            return sealed[0]
        try:  # the ledger's final report (B9), on every exit path: what was verified, unverified, unknown
            report = dict(port.final_report())
        except Exception as exc:  # noqa: BLE001 - a port that breaks its never-raises contract: say so
            report = {"final_report_error": f"{type(exc).__name__}: {exc}"}
        emit(kinds.RUN_FINISHED, {"status": status, "steps": state.steps, **extra, **report})
        sealed.append(RunResult(status, final, state.steps))
        log.sync()
        return sealed[0]

    def _interrupted() -> RunResult:
        try:
            return finish("interrupted")
        except OSError:
            return RunResult("interrupted", None, state.steps)

    _, prompt_sha = load_system_prompt()
    config = {
        "system_prompt_hash": prompt_sha,
        "render_policy": RENDER_POLICY,
        "model_id": profile.model,
        "provider": profile.provider,
        "sampling": profile.sampling,
        "profile_hash": profile_hash(profile),
        "port": port.fingerprint(),
    } | (extra_fingerprint or {})
    fingerprint = collect_fingerprint(config)
    state.start()  # the wall budget measures the run, not harness setup (adapter import, pipeline build)
    emit(kinds.RUN_STARTED, {"fingerprint": fingerprint})
    emit(kinds.PROMPT_PINNED, {"id": "v1", "sha256": prompt_sha})
    try:
        await port.agent_startup()  # writes tools.listed; BundleMissing propagates: the pipeline already sealed
        task = await port.input(task)
    except PipelineHalted as exc:
        return await done("halted", reason=exc.reason)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _interrupted()
    except Exception as exc:
        if log.last is not None and log.last.kind == kinds.RUN_FINISHED:
            raise  # refused to start (BundleMissing): the pipeline already sealed the log
        return await done("errored", error=f"{type(exc).__name__}: {exc}")
    emit(kinds.INPUT_RECEIVED, {"text": task})

    try:
        while True:
            stop = await port.loop_tick(state)
            if stop is not None:
                return await done("budget_exhausted" if stop.reason.startswith("budget:") else "halted", reason=stop.reason)
            state.steps += 1
            step_id = f"step-{state.steps}"
            emit(
                kinds.BUDGET_TICK,
                {"step": state.steps, "tokens_used": state.tokens_used, "elapsed_ms": state.elapsed_ms()},
                step_id=step_id,
            )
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
                actor=model_actor,
                step_id=step_id,
                blobs={"request": _put(log, rendered.request)},
            )
            try:
                resp = await port(rendered.request, step_id=step_id)
            except ModelRefused:
                return await done("refused")
            except PipelineHalted as exc:
                if exc.response is None:
                    raise
                # post_model_call halted: the response was produced, so it is recorded before finishing.
                _record_response(emit, log, profile, exc.response, model_actor, step_id)
                state.tokens_used += exc.response.usage.input + exc.response.usage.output
                return await done("halted", reason=exc.reason)
            _record_response(emit, log, profile, resp, model_actor, step_id)
            state.tokens_used += resp.usage.input + resp.usage.output
            if resp.stop_reason == "refusal":
                return await done("refused", resp.text or None)
            if not resp.tool_calls:
                final = await port.output(resp.text)
                emit(kinds.STEP_COMPLETED, {"step": state.steps}, step_id=step_id)
                log.sync()
                return await done("completed", final)

            proposals: dict[str, int] = {}
            for c in resp.tool_calls:
                args_hash = sha256_hex(c.args) if c.args is not None else None
                ev = emit(
                    kinds.TOOL_PROPOSED,
                    {
                        "call_id": c.id,
                        "name": c.name,
                        "args": c.args,
                        "args_hash": args_hash,
                        "parse_error": c.parse_error,
                    },
                    step_id=step_id,
                )
                proposals[c.id] = ev.seq
            results = await port.run_batch(resp.tool_calls, step_id=step_id)
            for r in results:
                emit(
                    kinds.TOOL_RESULT,
                    {
                        "call_id": r.call_id,
                        "name": r.name,
                        "text": r.text,
                        "is_error": r.is_error,
                        "origin": r.origin,
                        "purpose": "model_call",
                        "transport_outcome": r.transport_outcome,
                        **({"transport": r.transport} if r.transport is not None else {}),
                        **({"verification": r.verification} if r.verification is not None else {}),  # 6.9
                        **({"response": r.response} if r.response is not None else {}),  # 6.7 (C17)
                    },
                    actor=r.actor,
                    step_id=step_id,
                    # A dispatched result hangs off its own tool.dispatched; any other off its proposal (3.2).
                    parent_seq=r.dispatched_seq if r.dispatched_seq is not None else proposals.get(r.call_id),
                    approval_id=r.approval_id,
                )
            emit(kinds.STEP_COMPLETED, {"step": state.steps}, step_id=step_id)
            log.sync()
            if all(c.parse_error is not None for c in resp.tool_calls):
                state.parse_streak += 1
            else:
                state.parse_streak = 0
            if port.halted:
                return await done("halted", reason=port.halted)
            if state.parse_streak >= budgets.parse_failures:
                return await done("halted", reason="parse_failures")
    except PipelineHalted as exc:
        return await done("halted", reason=exc.reason)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _interrupted()
    except Exception as exc:  # noqa: BLE001 - any failure ends the run without an answer (§4.5)
        return await done("errored", error=f"{type(exc).__name__}: {exc}")


def _put(log: EventLog, obj: ModelRequest | ModelResponse) -> str:
    return log.blobs.put_json(obj.model_dump(mode="json"))


def _record_response(emit, log: EventLog, profile: ModelProfile, resp: ModelResponse, actor: str, step_id: str):
    emit(
        kinds.MODEL_RESPONSE,
        {
            "provider": profile.provider,
            "model": resp.model,
            "stop_reason": resp.stop_reason,
            "usage": resp.usage.model_dump(mode="json"),
            "latency_ms": resp.latency_ms,
            "text": resp.text,
            "tool_calls": [c.model_dump(mode="json") for c in resp.tool_calls],
        },
        actor=actor,
        step_id=step_id,
        blobs={"response": _put(log, resp)},
    )

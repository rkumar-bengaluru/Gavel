"""The ReAct loop (design §9.1). Appends every core event; ports do the work."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any, Literal

from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState, budgets_record
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.exposure import terminal
from gavel.core.fingerprint import collect_fingerprint
from gavel.core.phases import prompts_hash
from gavel.core.ports import GovernedPort, PipelineHalted
from gavel.core.render import RENDER_POLICY, load_system_prompt
from gavel.core.step import StepContext, model_step
from gavel.models.base import ModelRefused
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
    } | budgets_record(budgets, profile.token_budget) | (extra_fingerprint or {})
    if profile.size_class == "small":  # P2: frontier fingerprints keep their keys
        config["phase_prompts_hash"] = prompts_hash()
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
            try:
                out = await model_step(StepContext(profile, port, log, emit, step_id, state, budgets, model_actor))
            except ModelRefused:
                return await done("refused")
            if out.refused:
                return await done("refused", out.text or None)
            if out.halted is not None:  # F12: a budget ran out between two calls of the step (as at the tick, R11)
                return await done("budget_exhausted", reason=out.halted)
            if not out.calls and not out.parse_failed:  # a parse failure with no call goes on (rule c)
                final = await port.output(out.text)
                emit(kinds.STEP_COMPLETED, {"step": state.steps}, step_id=step_id)
                log.sync()
                return await done("completed", final)

            proposals: dict[str, int] = {}
            aliases = port.aliases  # D14: the canonical name before any gate; tool.proposed keeps the name as called
            calls = [c.model_copy(update={"name": aliases[c.name], "name_as_called": c.name}) if c.name in aliases else c
                     for c in out.calls]  # D7: feedback names the call as made
            for c, called in zip(calls, out.calls, strict=True):
                args_hash = sha256_hex(c.args) if c.args is not None else None
                ev = emit(
                    kinds.TOOL_PROPOSED,
                    {
                        "call_id": c.id,
                        "name": c.name,
                        **({"name_as_called": called.name} if called.name != c.name else {}),
                        "args": c.args,
                        "args_hash": args_hash,
                        "parse_error": c.parse_error,
                    },
                    step_id=step_id,
                )
                proposals[c.id] = ev.seq
            results = await port.run_batch(calls, step_id=step_id) if calls else []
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
            state.parse_streak = state.parse_streak + 1 if out.parse_failed else 0
            if port.halted:
                return await done("halted", reason=port.halted)
            if state.parse_streak >= budgets.parse_failures:
                return await done("halted", reason="parse_failures")
            if (end := terminal(calls, results)) is not None:  # D5: after the halt checks (F30)
                r, text = end
                if r.name == "finish":  # through the output hook, which compares the claim with the ledger
                    return await done("completed", await port.output(text))
                emit(kinds.ESCALATION_RAISED, {"source": "model", "reason": text, "call_id": r.call_id}, step_id=step_id)
                return await done("halted", reason="escalated:model")
    except PipelineHalted as exc:
        return await done("halted", reason=exc.reason)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _interrupted()
    except Exception as exc:  # noqa: BLE001 - any failure ends the run without an answer (§4.5)
        return await done("errored", error=f"{type(exc).__name__}: {exc}")

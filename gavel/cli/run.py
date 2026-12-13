"""`gavel run`, `gavel prompt show` and `gavel replay --exact`."""

from __future__ import annotations

import asyncio
import getpass
import json
import socket
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from gavel.approval.cli import CLIApprovalPort
from gavel.change.executor import InProcessChangeExecutor
from gavel.cli.escape import escape_lines, escape_text
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.render import render
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.bundle import BundleMissing, required_interceptors
from gavel.intercept.contract import Interceptor, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.cache import ModelCache
from gavel.models.factory import make_adapter
from gavel.models.profiles import load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.registry import DuplicateVisibleTool
from gavel.tools.servers import IMPLS, WINSIM_SCENARIO, ServerSpec

EXIT_CODES = {
    "completed": 0,
    "errored": 1,
    "halted": 1,
    "refused": 3,
    "budget_exhausted": 3,
    "interrupted": 130,
}


def _refused_at_startup(reason: str) -> bool:
    """Halt reasons of WamConfigGate's agent_startup check: the run never reached its task."""
    return reason in ("wam_confirmation_off", "wam_config_unreadable") or reason.startswith("wam_config_unreadable:")


_SERVER_START = "ServerError: server failed to start: "


def _server_start_error(error: str) -> str | None:
    """The one line to print when a run errored because a server failed to start (escaped), else None."""
    if not error.startswith(_SERVER_START):
        return None
    return f"server failed to start: {escape_text(error.removeprefix(_SERVER_START))}"


def _entry_line(kind: str, e: object) -> str:
    if not isinstance(e, dict):
        return f"  {kind}: {escape_text(e)}"
    state = e.get("state")
    if e.get("failure_phase"):
        state = f"{state}, {e.get('failure_phase')}"
    shown = "{} {} {} (call {})".format(e.get("tool"), e.get("target"), state, e.get("call_id"))
    return f"  {kind}: {escape_text(shown)}"


def _report_lines(finished: dict) -> list[str]:
    """After every run (final review M3): the halt reason, then the ledger's final report (6.9, B9) as run.finished
    logged it: the counts, then each entry whose change is not verified in place. All of it escaped."""
    lines: list[str] = []
    if finished.get("status") not in (None, "completed") and isinstance(finished.get("reason"), str):
        lines.append(f"halt reason: {escape_text(finished['reason'])}")
    if "final_report_error" in finished:
        return [*lines, f"ledger: unreadable: {escape_text(finished['final_report_error'])}"]
    ledger = finished.get("ledger")
    if not isinstance(ledger, dict):
        return lines  # no ledger entry this run
    if "error" in ledger:
        return [*lines, f"ledger: unreadable: {escape_text(ledger['error'])}"]
    groups = {k: ledger.get(k) if isinstance(ledger.get(k), list) else [] for k in ("verified", "unverified", "unknown")}
    lines.append("ledger: " + ", ".join(f"{len(v)} {k}" for k, v in groups.items()))
    for kind in ("unverified", "unknown"):
        lines.extend(_entry_line(kind, e) for e in groups[kind])
    return lines


def _servers(
    impl: str | None, scenario: str | None, seed: int | None, fault: str | None = None, fault_slot: int | None = None,
) -> list[ServerSpec]:
    if impl is None:
        return []
    _, factory = IMPLS[impl]
    extra = {} if fault is None else {"fault": fault, "fault_slot": 1 if fault_slot is None else fault_slot}
    return [factory(Path(scenario) if scenario else WINSIM_SCENARIO, 7 if seed is None else seed, **extra)]


def cmd_run(
    profile_name: str, task: str, runs_dir: str, cache: bool, *, impl: str | None = None,
    scenario: str | None = None, seed: int | None = None, fault: str | None = None, fault_slot: int | None = None,
    toy: bool = False,
) -> int:
    """The Pipeline's run() closes every server in its finally (Task 2), so an interrupt leaves no child."""
    profile = load_profile(profile_name)
    servers = _servers(impl, scenario, seed, fault, fault_slot)  # a missing scenario fails here, before a log exists
    registry = local_registry(servers)  # manifests and pin files: a bad one fails here, before a log exists
    toy_on = impl is None or toy  # the toy server is off under --impl winsim unless --toy is given
    if not toy_on:
        registry.set_definitions("toy", [], impl="local")
    run_id = new_ulid()
    run_dir = Path(runs_dir) / run_id
    log = EventLog.create(run_dir, run_id)
    principal = "user:" + getpass.getuser()
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()  # shared by BudgetGate and the loop, which updates it
    # One per run: the Pipeline and LedgerGate share it (C10).
    executor = InProcessChangeExecutor(registry, servers=servers)
    interceptors: list[Interceptor] = required_interceptors(registry, budgets, state, executor)
    if cache:
        interceptors.append(ModelCacheWrap(ModelCache(Path(".cache/models")), profile))
    pipeline = Pipeline(
        interceptors,
        log,
        Principal(user=principal, host=socket.gethostname(), elevation="standard", session_id=run_id),
        CLIApprovalPort(Console()),
        run_mode="bench" if fault is not None else "live",
        tools={name: fn for name, (_, fn) in TOOLS.items()} if toy_on else {},
        registry=registry,
        servers=servers,
        adapter=make_adapter(profile),
        executor=executor,
    )
    try:
        result = asyncio.run(
            run(
                task,
                profile=profile,
                port=pipeline,
                log=log,
                principal=principal,
                budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": profile_name, "toy": toy_on},
            )
        )
    except BundleMissing as exc:
        print(f"refused to start: missing {', '.join(exc.missing)}")
        return 1
    except DuplicateVisibleTool as exc:
        print(f"refused to start: duplicate tool names {escape_text(', '.join(exc.names))}")
        return 1
    except KeyboardInterrupt:
        print(f"interrupted: {run_dir}")
        return 130
    finally:
        log.close()
    last = log.last.payload if log.last is not None else {}
    reason = last.get("reason", "")
    if result.status == "halted" and result.steps == 0 and _refused_at_startup(reason):
        print(f"refused to start: {escape_text(reason)}")
        print(run_dir)
        return 1
    if result.status == "errored" and (line := _server_start_error(last.get("error", ""))) is not None:
        print(line)
    if isinstance(shutdown_error := last.get("shutdown_error"), str):  # the status stands; say the shutdown failed
        print(f"warning: shutdown failed: {escape_text(shutdown_error)}", file=sys.stderr)
    print(run_dir)
    print(escape_lines(result.final_text) if result.final_text is not None else f"[{result.status}]")
    for line in _report_lines(last):
        print(line)
    return EXIT_CODES[result.status]


def cmd_prompt_show(profile_name: str, task: str) -> int:
    profile = load_profile(profile_name)
    adapter = make_adapter(profile)
    with tempfile.TemporaryDirectory() as tmp:
        log = EventLog.create(Path(tmp), "prompt-show")
        try:
            log.append(
                kinds.INPUT_RECEIVED, {"text": task}, actor="harness", on_behalf_of="user:prompt-show"
            )
            rendered = render(log.events, profile, [s for s, _ in TOOLS.values()], log.blobs)
        finally:
            log.close()
    print(json.dumps(adapter.build_payload(rendered.request), ensure_ascii=False, indent=2))
    return 0


def cmd_replay_exact(run_dir: str) -> int:
    from gavel.replay.exact import ReplayDivergence, ReplayRefused, replay_exact

    src = Path(run_dir).resolve()
    replay_id = new_ulid()  # one ULID names both the replay folder and the replay log's run_id
    out_dir = src.parent / f"{src.name}.replay-{replay_id}"
    try:
        report = replay_exact(src, out_dir, run_id=replay_id)
    except ReplayRefused as exc:
        print(f"refused: {escape_text(exc)}")
        return 1
    except ReplayDivergence as div:
        print(f"divergence: {escape_text(div)}")
        return 1
    if report.warning:
        print(f"warning: {escape_text(report.warning)}")
    for note in report.notes:
        print(f"note: {escape_text(note)}")
    if report.served_timeouts > 0:
        print(f"note: {report.served_timeouts} recorded gate timeouts served, not re-evaluated")
    if report.equal:
        print(f"fidelity: equal ({report.events} events)")
        return 0
    print(f"fidelity: DIFFERENT {escape_text(json.dumps(report.first_diff, ensure_ascii=False))}")
    return 1

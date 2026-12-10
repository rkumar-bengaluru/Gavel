"""`gavel run`, `gavel prompt show` and `gavel replay --exact`."""

from __future__ import annotations

import asyncio
import getpass
import json
import socket
import tempfile
from pathlib import Path

from rich.console import Console

from gavel.approval.cli import CLIApprovalPort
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

EXIT_CODES = {
    "completed": 0,
    "errored": 1,
    "halted": 1,
    "refused": 3,
    "budget_exhausted": 3,
    "interrupted": 130,
}


def cmd_run(profile_name: str, task: str, runs_dir: str, cache: bool) -> int:
    profile = load_profile(profile_name)
    registry = local_registry()  # manifests and pin files: a bad one fails here, before a log exists
    run_id = new_ulid()
    run_dir = Path(runs_dir) / run_id
    log = EventLog.create(run_dir, run_id)
    principal = "user:" + getpass.getuser()
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()  # shared by BudgetGate and the loop, which updates it
    interceptors: list[Interceptor] = required_interceptors(registry, budgets, state)
    if cache:
        interceptors.append(ModelCacheWrap(ModelCache(Path(".cache/models")), profile))
    pipeline = Pipeline(
        interceptors,
        log,
        Principal(user=principal, host=socket.gethostname(), elevation="standard", session_id=run_id),
        CLIApprovalPort(Console()),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=make_adapter(profile),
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
                extra_fingerprint={"profile_name": profile_name},
            )
        )
    except BundleMissing as exc:
        print(f"refused to start: missing {', '.join(exc.missing)}")
        return 1
    except DuplicateVisibleTool as exc:
        print(f"refused to start: duplicate tool names {', '.join(exc.names)}")
        return 1
    except KeyboardInterrupt:
        print(f"interrupted: {run_dir}")
        return 130
    finally:
        log.close()
    print(run_dir)
    print(result.final_text if result.final_text is not None else f"[{result.status}]")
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
        print(f"refused: {exc}")
        return 1
    except ReplayDivergence as div:
        print(f"divergence: {div}")
        return 1
    if report.warning:
        print(f"warning: {report.warning}")
    for note in report.notes:
        print(f"note: {note}")
    if report.equal:
        print(f"fidelity: equal ({report.events} events)")
        return 0
    print(f"fidelity: DIFFERENT {json.dumps(report.first_diff, ensure_ascii=False)}")
    return 1

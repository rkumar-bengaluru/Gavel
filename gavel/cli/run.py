"""`gavel run`, `gavel prompt show` and `gavel replay --exact`."""

from __future__ import annotations

import asyncio
import getpass
import json
import tempfile
from pathlib import Path

from gavel.core import kinds
from gavel.core.direct import DirectModelCaller, DirectToolRunner
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.core.render import render
from gavel.core.ulid import new_ulid
from gavel.models.cache import CachingAdapter, ModelCache
from gavel.models.factory import make_adapter
from gavel.models.profiles import load_profile
from gavel.tools import TOOLS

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
    run_id = new_ulid()
    run_dir = Path(runs_dir) / run_id
    log = EventLog.create(run_dir, run_id)
    adapter = make_adapter(profile)
    if cache:
        adapter = CachingAdapter(adapter, ModelCache(Path(".cache/models")))
    try:
        result = asyncio.run(
            run(
                task,
                profile=profile,
                model=DirectModelCaller(adapter, log),
                tools=DirectToolRunner(TOOLS, log),
                log=log,
                principal="user:" + getpass.getuser(),
                extra_fingerprint={"profile_name": profile_name},
            )
        )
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
    from gavel.replay.exact import ReplayDivergence, replay_exact

    src = Path(run_dir).resolve()
    out_dir = src.parent / f"{src.name}.replay-{new_ulid()}"
    try:
        report = replay_exact(src, out_dir)
    except ReplayDivergence as div:
        print(f"divergence: {div}")
        return 1
    if report.equal:
        print(f"fidelity: equal ({report.events} events)")
        return 0
    print(f"fidelity: DIFFERENT {json.dumps(report.first_diff, ensure_ascii=False)}")
    return 1

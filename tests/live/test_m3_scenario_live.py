"""The spooler maintenance scenario live under render v2 (M3c Task 9; the M3 exit evidence). GAVEL_LIVE_PROFILE
(default qwen3-8b, local Ollama, free) picks the profile; a non-ollama provider is skipped unless GAVEL_LIVE_BILLED=1
(never falls back to another profile). Run with `uv run pytest -m live tests/live/test_m3_scenario_live.py -q -s`.

For each of the six faults: up to three attempts, WinSim seeds 7, 8 and 9, against stdio WinSim in real time
(time_scale 1), the scripted human approving every pre-execution card and halting at every post-execution one. A
live model may never make the faulted call, or make another eligible call first (which takes the fault's slot):
such an attempt is recorded and the next seed tried. The first attempt whose fault fires on its D12 call must hold
its row (tests/scenario/rows.py, the same checker as the scripted test, with the model's own plan of writes). Its
two sides are judged apart and both recorded: gavel_side (check_gavel_side) and goal (check_goal); both must pass.
Every attempt must replay exactly (`gavel replay --exact`), verify intact (`gavel log verify`) and show no
divergence under cut-point replay against a copy of the shipped lists.yaml.

Runs land in runs/<run_id> under the repo (gitignored); every attempt is printed and appended to
runs/m3c_live_attempts.jsonl. late_commit waits the 10 s call timeout plus the 60 s settle deadline in real time.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.request
from pathlib import Path

import pytest
from scenario.envfile import load_env_file
from scenario.harness import FAULTS, TASK, human, run_scenario
from scenario.rows import fault_hit_its_call, payloads, run_events, state_dump, verdicts

from gavel.bench.grade import final_state, grade, initial_state
from gavel.cli.logview import cmd_verify
from gavel.cli.replay import cmd_replay_cut_point
from gavel.cli.run import cmd_replay_exact
from gavel.core import kinds
from gavel.models.factory import make_adapter
from gavel.models.profiles import load_profile
from gavel.policies import LISTS_PATH

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
PROFILE_NAME = os.environ.get("GAVEL_LIVE_PROFILE", "qwen3-8b")
ATTEMPTS_LOG = ROOT / "runs" / "m3c_live_attempts.jsonl"


@pytest.fixture(scope="module")
def profile():
    """Loaded when a live test runs, so a wrong GAVEL_LIVE_PROFILE cannot break collection under -m "not live"."""
    return load_profile(PROFILE_NAME)


@pytest.fixture(scope="module", autouse=True)
def profile_is_available(profile) -> None:
    """Skip (never fall back to another profile) unless the chosen profile is usable and allowed."""
    if profile.provider != "ollama":
        if os.environ.get("GAVEL_LIVE_BILLED") != "1":
            pytest.skip(f"{PROFILE_NAME} is billed: set GAVEL_LIVE_BILLED=1 to run it")
        load_env_file(ROOT / ".env")
        if not bool(os.environ.get("ANTHROPIC_API_KEY")):
            pytest.skip("ANTHROPIC_API_KEY is not set")
        return
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=5) as resp:
            models = {m.get("name") for m in json.load(resp).get("models", [])}
    except OSError as exc:
        pytest.skip(f"Ollama is not reachable on localhost:11434: {exc}")
    if profile.model not in models:
        pytest.skip(f"Ollama does not serve {profile.model}")


@pytest.fixture(scope="module")
def policy_dir(tmp_path_factory) -> Path:
    """A policy dir holding a copy of the shipped lists.yaml."""
    d = tmp_path_factory.mktemp("policies")
    shutil.copyfile(LISTS_PATH, d / "lists.yaml")
    return d


def _summary(run_dir: Path, fault: str, seed: int, hit: bool) -> dict:
    """One attempt: the run id, what the model did (its writes in order), how the run ended and its grade."""
    events = run_events(run_dir)
    (fin,) = payloads(events, kinds.RUN_FINISHED)
    dump = state_dump(events)
    g = grade(TASK, initial_state(TASK.scenario), final_state(dump))
    return {
        "fault": fault,
        "seed": seed,
        "run_id": run_dir.name,
        "faulted_call_made": hit,
        "writes": [(p["tool"], p["target"]) for p in payloads(events, kinds.LEDGER_OPENED)],
        "faults": [(f.get("tool"), f.get("targets")) for f in dump.get("faults") or []],
        "status": fin["status"],
        "reason": fin.get("reason"),
        "goal_met": g.goal_met,
        "changed_outside_allowed": g.changed_outside_allowed,
        "steps": fin.get("steps"),
    }


@pytest.mark.parametrize("fault", FAULTS)
def test_scenario_live(fault, policy_dir, profile):
    seeds = (7, 8, 9) if profile.provider == "ollama" else (7,)
    attempts = []
    for seed in seeds:
        run_dir = run_scenario(
            ROOT, fault, adapter=make_adapter(profile), approvals=human(), inproc=False,
            seed=seed, call_timeout_s=10, profile_name=PROFILE_NAME,
        )
        replayed, verified = cmd_replay_exact(str(run_dir)), cmd_verify(str(run_dir))
        cut = cmd_replay_cut_point([str(run_dir)], str(policy_dir))
        hit = fault_hit_its_call(run_dir, fault)
        # Both sides of the row, judged apart: Gavel's (whatever the model achieved) and the goal (the model's).
        judged = verdicts(run_dir, fault, planned_writes=None) if hit else {"gavel_side": "n/a", "goal": "n/a"}
        attempt = _summary(run_dir, fault, seed, hit) | judged | {"profile": PROFILE_NAME, "replay_exact": replayed, "cut_point": cut,
            "log_verify": verified}
        attempts.append(attempt)
        print(f"\nM3C-LIVE {json.dumps(attempt)}", flush=True)
        ATTEMPTS_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ATTEMPTS_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(attempt) + "\n")
        assert replayed == 0, f"{run_dir.name}: gavel replay --exact was not equal"
        assert verified == 0, f"{run_dir.name}: gavel log verify was not intact"
        assert cut == 0, f"{run_dir.name}: cut-point replay diverged"
        if hit:
            assert judged == {"gavel_side": "pass", "goal": "pass"}, f"{run_dir.name}: {judged}"
            return
    pytest.fail(f"{fault}: the model never made the faulted call in seeds {seeds}: {attempts}")

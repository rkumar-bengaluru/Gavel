"""Task 19 test helpers: a valid pre-registration, a git repo that holds it committed, a golden root with one sealed
heldout task, and a FakeAdapter factory whose script fits the arm's tool format. Generic data only (public repo)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml
from conftest import FakeAdapter, make_response

from fakes import arm_overrides
from gavel.models.base import ToolCallReq
from gavel.study import golden
from gavel.study.golden import GoldenTask, load_golden
from gavel.study.power import Pilot, prereg_mdes

PILOT = {"sd_between": 0.2, "sd_within": 0.3, "k": 2, "sd_between_int": 0.3, "sd_within_int": 0.4}
SCREEN_TASKS = ["abstain_starttype", "events_recent_errors"]


def mdes(n_tasks: int, k: int, pilot: dict = PILOT, alpha: float = 0.05, power: float = 0.8) -> tuple[float, float]:
    return prereg_mdes(n_tasks, Pilot(**pilot), k, alpha, power)


def prereg_doc(**changes: Any) -> dict:
    """A runnable screening prereg (arms A and D on two dev tasks, k 2), with its MDEs computed at its k, then
    `changes` applied (a value of None removes the key). Pass n_tasks-affecting changes before computing: the MDEs
    are recomputed unless `mde`/`mde_interaction` are given."""
    doc: dict[str, Any] = {
        "id": "t19-screen", "experiment": "primary_2x2", "profile": "test-frontier",
        "arms": {"A": arm_overrides("A"), "D": arm_overrides("D")}, "split": "dev", "tasks": list(SCREEN_TASKS),
        "k": 2, "seed_base": 100, "budgets": {"tokens": 100000}, "primary_metric": "success",
        "primary_contrast": "D-A", "alpha": 0.05, "power": 0.8, "pilot": dict(PILOT), "max_mde": 10.0,
        "owner_approved": "owner, 2026-12-15",
    }
    doc.update({k: v for k, v in changes.items() if k not in ("mde", "mde_interaction")})
    n = len(doc["tasks"]) if doc.get("tasks") else len(load_golden(doc["split"] if doc["split"] != "all" else None,
                                                                    root=golden.GOLDEN_DIR))
    if n and isinstance(doc.get("k"), int) and doc["k"] > 0:
        doc["mde"], doc["mde_interaction"] = mdes(n, doc["k"], doc["pilot"], doc["alpha"], doc["power"])
    for key in ("mde", "mde_interaction"):
        if key in changes:
            doc[key] = changes[key]
    return {k: v for k, v in doc.items() if v is not None}


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                          *args], capture_output=True, text=True, check=True)
    return out.stdout


def committed_prereg(repo: Path, doc: dict, name: str = "prereg.yaml") -> Path:
    """`doc` written to <repo>/<name> and committed in a fresh repo."""
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        git(repo, "init", "-q")
    path = repo / name
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", "prereg")
    return path


def heldout_root(tmp: Path) -> Path:
    """The shipped dev golden tasks plus one heldout task (a copy of a dev call task), sealed. The shipped heldout
    files are never copied (nor read): only the dev ids are listed."""
    root = tmp / "golden"
    root.mkdir()
    for t in load_golden("dev"):
        shutil.copy(golden.GOLDEN_DIR / f"{t.id}.yaml", root / f"{t.id}.yaml")
    doc = yaml.safe_load((golden.GOLDEN_DIR / "abstain_starttype.yaml").read_text(encoding="utf-8"))
    doc.update(id="ho_abstain", split="heldout")
    (root / "ho_abstain.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    (root / golden.SEALED).write_text(json.dumps(golden.seal(root)), encoding="utf-8")
    return root


def _call(name: str, args: dict) -> ToolCallReq:
    return ToolCallReq(id="c1", name=name, args=args, raw_args=None, parse_error=None)


def script_for(profile) -> list:
    """One step that ends the run with finish: the category phase for category_then_tools (arms B, D), then a native
    call (arms A, B) or the NLT phases (selection and arguments)."""
    category = [make_response("services")] if profile.exposure == "category_then_tools" else []
    if profile.tool_format == "native":  # arm B answers the category phase first too
        return [*category, make_response(tool_calls=[_call("finish", {"summary": "Done."})])]
    return [*category, make_response("finish: YES"), make_response('{"summary": "Done."}')]


def fake_factory(seen: list | None = None, *, complete_faults: dict[int, BaseException] | None = None,
                 factory_faults: dict[int, BaseException] | None = None, preflight_error: BaseException | None = None):
    """An adapter factory for run_prereg: a FakeAdapter scripted for the profile; `seen` collects the profiles.
    run_prereg's first call builds the preflight adapter (call 0); call n >= 1 builds the n-th cell's adapter, in
    arm -> task -> seed order. `complete_faults[n]` is raised from that adapter's `complete` (the path a real Ollama
    fault or a Ctrl+C takes inside the run), `factory_faults[n]` from the factory itself, and `preflight_error` from
    the preflight adapter's `preflight()` (M6b D5)."""
    calls = [0]

    def make(profile):
        n = calls[0]
        calls[0] += 1
        if seen is not None:
            seen.append(profile)
        if factory_faults and n in factory_faults:
            raise factory_faults[n]
        script = [complete_faults[n]] if complete_faults and n in complete_faults else script_for(profile)
        return FakeAdapter(profile, script, preflight_error=preflight_error if n == 0 else None)
    return make


def allow_test_profile(monkeypatch) -> None:
    """`gavel bench run` refuses a `test-` profile (M6b final fix M6); a CLI test that runs a prereg past
    check_runnable lifts that one refusal, and only it."""
    monkeypatch.setattr("gavel.cli.bench._test_profile_refusals", lambda p: [])


def task(task_id: str) -> GoldenTask:
    (t,) = [t for t in load_golden(None, root=golden.GOLDEN_DIR) if t.id == task_id]
    return t

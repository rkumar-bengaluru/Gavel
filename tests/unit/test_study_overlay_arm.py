"""M6b D6: an arm selects a description overlay by name (`overlay: <name>`, not a profile field), recorded as
config.port.overlay_profile so the run replays; an unknown overlay is refused; and `gavel tools failures` never reads
the runs of a final (a dir holding FINAL.lock). Overlays come from a test-only copy of the manifest tree."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fakes import arm_overrides
from fakes.overlays import OVTEST, overlay_manifest_root
from fakes.study import committed_prereg, fake_factory, prereg_doc, task

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.models.profiles import load_profile
from gavel.study.approvals import BenchApprovalPort
from gavel.study.assemble import RunSpec, run_once
from gavel.study.prereg import LOCK, PreregRefused, check_runnable, load_prereg
from gavel.study.runner import run_prereg
from gavel.tools.servers import winsim_spec

TASK = "abstain_starttype"
FIXTURE_RUN = Path(__file__).parents[1] / "replay" / "fixtures" / "conformance_loop_run"


def _doc(overlay: object | None) -> dict:
    arms = {"A": arm_overrides("A"), **({"B": {**arm_overrides("A"), "overlay": overlay}} if overlay else {})}
    return prereg_doc(id="t4-overlay", arms=arms, tasks=[TASK], k=1, primary_contrast="B-A" if overlay else "A-A")


def _run(results: Path, arm: str) -> Path:
    (run,) = [p.parent for p in (results / arm).rglob("events.jsonl")]
    return run


def _first(run: Path) -> dict:
    return read_events(run / "events.jsonl")[0][0].payload["fingerprint"]


def _shown(run: Path) -> list[str]:
    events = read_events(run / "events.jsonl")[0]
    return next(e.payload["exposure"]["tools"] for e in events if e.kind == kinds.CONTEXT_RENDERED)


def test_arm_overlay_selects_aliases(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", overlay_manifest_root(tmp_path, {"services_get": "find_service"}))
    p = load_prereg(committed_prereg(tmp_path / "repo", _doc(OVTEST)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    b, a = _run(results, "B"), _run(results, "A")
    assert "find_service" in _shown(b) and "services_get" not in _shown(b)
    assert "services_get" in _shown(a) and "find_service" not in _shown(a)
    assert _first(b)["config"]["port"]["overlay_profile"] == OVTEST
    assert "overlay_profile" not in _first(a)["config"]["port"]  # no overlay for the profile itself (P2)
    assert "overlay" not in _first(b)["config"]["profile_overrides"]  # not a profile field
    capsys.readouterr()
    assert main(["replay", "--exact", str(b)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")


def test_arm_without_overlay_unchanged(tmp_path):
    """An arm with no `overlay` runs as before M6b: its fingerprint is the one a RunSpec without overlay_profile (the
    M6a assembly) records for the same cell, and it carries no overlay_profile key."""
    p = load_prereg(committed_prereg(tmp_path / "repo", _doc(None)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    t, seed = task(TASK), p.seed_base
    overrides = {**arm_overrides("A"), "seed": seed}
    servers = [winsim_spec(t.scenario, seed, catalogue="full")]
    _, m6a = run_once(RunSpec(
        profile_name=p.profile, overrides=overrides, task_text=t.prompt, servers=servers,
        runs_dir=str(tmp_path / "m6a"), approval_port=BenchApprovalPort(servers, []),
        adapter_factory=fake_factory(), budgets=Budgets(**{"wall_s": float("inf"), **p.budgets, "steps": 1}),
        run_mode="live", profile=load_profile(p.profile, overrides)))
    assert _first(_run(results, "A")) == _first(m6a)
    assert "overlay_profile" not in _first(m6a)["config"]["port"]


def test_unknown_overlay_refused(tmp_path):
    repo = tmp_path / "repo"
    p = load_prereg(committed_prereg(repo, _doc("nope")))
    refusals = check_runnable(p, repo=repo, cache=False, runs_root=tmp_path / "runs")
    assert [r for r in refusals if r.startswith("unknown_overlay")] == ["unknown_overlay:B:nope"]
    assert not [r for r in refusals if r.startswith("profile_error")]  # `overlay` is not a profile field
    with pytest.raises(PreregRefused, match="unknown_overlay"):
        run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


def test_known_overlay_not_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", overlay_manifest_root(tmp_path, {"services_get": "find_service"}))
    repo = tmp_path / "repo"
    p = load_prereg(committed_prereg(repo, _doc(OVTEST)))
    assert not [r for r in check_runnable(p, repo=repo, cache=False, runs_root=tmp_path / "runs")
                if r.startswith(("unknown_overlay", "profile_error"))]


def test_failures_refuses_final_runs(tmp_path, capsys):
    """A run under a dir holding FINAL.lock is refused before any run is read; the same run elsewhere is read."""
    results = tmp_path / "runs" / "study" / "t4-final"
    run = results / "A" / TASK / "1000000" / "run1"
    shutil.copytree(FIXTURE_RUN, run)
    assert main(["tools", "failures", str(run)]) == 0
    capsys.readouterr()
    (results / LOCK).write_text("x\n", encoding="utf-8")
    plain = tmp_path / "plain"
    shutil.copytree(FIXTURE_RUN, plain)
    assert main(["tools", "failures", str(plain), str(run)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: final_runs:") and str(results.resolve()) in out
    assert len(out.splitlines()) == 1  # refused before any run was read, the plain one included


def test_lint_refuses_final_runs(tmp_path, capsys):
    """M6b final fix M3: `gavel tools lint --runs` refuses a final's runs as failures does, before reading any."""
    results = tmp_path / "runs" / "study" / "t4-final"
    run = results / "A" / TASK / "1000000" / "run1"
    shutil.copytree(FIXTURE_RUN, run)
    assert main(["tools", "lint", "--runs", str(run)]) in (0, 1)
    capsys.readouterr()
    (results / LOCK).write_text("x\n", encoding="utf-8")
    plain = tmp_path / "plain"
    shutil.copytree(FIXTURE_RUN, plain)
    assert main(["tools", "lint", "--runs", str(plain), str(run)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: final_runs:") and str(results.resolve()) in out
    assert len(out.splitlines()) == 1

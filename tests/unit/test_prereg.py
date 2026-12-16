"""Task 19: the pre-registration and its refusals (M6 D15; F8, F10, F11; Owner answer B)."""

from __future__ import annotations

import pytest
import yaml
from fakes.study import committed_prereg, prereg_doc

from gavel.study.prereg import (
    FINAL_EXPERIMENTS,
    NO_MDE_EXPERIMENTS,
    SEED_RANGES,
    PreregError,
    check_runnable,
    load_prereg,
    mde_refusals,
)

# A case's refusal code, where the test id is not the code itself.
CODE = {"anthropic_profile": "not_ollama", "real_wam_impl": "not_winsim", "null_arm_thinking": "null_arm_field",
        "null_arm_arg_mode": "null_arm_field", "all_not_final": "heldout_not_final"}


def _doc(bad: str) -> dict:
    base = prereg_doc()
    arm_a = {k: v for k, v in base["arms"]["A"].items() if k != "thinking"}
    arm_d = {k: v for k, v in base["arms"]["D"].items() if k != "arg_mode"}
    return {
        "dirty_tree": base, "cache": base, "already_run": prereg_doc(experiment="go_no_go", split="heldout", tasks=None,
                                                                        seed_base=1_000_000),
        "unapproved": prereg_doc(owner_approved=""),
        "no_mde": prereg_doc(mde=None),
        "mde_mismatch": prereg_doc(mde=base["mde"] + 1e-6),
        "mde_interaction_mismatch": prereg_doc(mde_interaction=base["mde_interaction"] + 1e-6),
        "mde_above_max": prereg_doc(max_mde=base["mde"] / 2),
        "anthropic_profile": prereg_doc(profile="claude-opus"),
        "real_wam_impl": prereg_doc(impl="wam"),
        "null_arm_thinking": prereg_doc(arms={"A": arm_a, "D": base["arms"]["D"]}),
        "null_arm_arg_mode": prereg_doc(arms={"A": base["arms"]["A"], "D": arm_d}),
        "heldout_not_final": prereg_doc(split="heldout", tasks=None, seed_base=1_000_000),
        "all_not_final": prereg_doc(split="all", tasks=None),
        "final_not_heldout": prereg_doc(experiment="go_no_go"),
        "seed_range": prereg_doc(seed_base=SEED_RANGES["dev"][1] - 1),
    }[bad]


def test_constants():
    assert FINAL_EXPERIMENTS == frozenset({"go_no_go", "overlay_promotion"})
    assert SEED_RANGES == {"dev": (0, 1_000_000), "heldout": (1_000_000, 2_000_000)}


def test_runnable_prereg_has_no_refusal(tmp_path):
    path = committed_prereg(tmp_path / "repo", prereg_doc())
    p = load_prereg(path)
    assert (p.id, p.experiment, p.k, p.seed_base, sorted(p.arms)) == ("t19-screen", "primary_2x2", 2, 100, ["A", "D"])
    assert check_runnable(p, repo=tmp_path / "repo", cache=False, runs_root=tmp_path / "runs") == []


@pytest.mark.parametrize("bad", ["dirty_tree", "unapproved", "no_mde", "mde_mismatch", "mde_interaction_mismatch",
                                 "mde_above_max", "anthropic_profile", "cache", "real_wam_impl",
                                 "null_arm_thinking", "null_arm_arg_mode", "heldout_not_final",
                                 "all_not_final", "final_not_heldout", "seed_range", "already_run"])
def test_prereg_refusals(bad, tmp_path):
    repo, runs = tmp_path / "repo", tmp_path / "runs"
    path = committed_prereg(repo, _doc(bad))
    if bad == "dirty_tree":
        path.write_text(path.read_text(encoding="utf-8") + "# edited after commit\n", encoding="utf-8")
    if bad == "already_run":
        (runs / "study" / "t19-screen").mkdir(parents=True)
        (runs / "study" / "t19-screen" / "FINAL.lock").write_text("", encoding="utf-8")
    refusals = check_runnable(load_prereg(path), repo=repo, cache=bad == "cache", runs_root=runs)
    codes = [r.split(":", 1)[0] for r in refusals]
    assert CODE.get(bad, bad) in codes, refusals
    if bad.startswith("null_arm_"):
        field = bad.removeprefix("null_arm_")
        assert any(r.startswith("null_arm_field") and field in r for r in refusals), refusals


def test_untracked_prereg_is_dirty(tmp_path):
    repo = tmp_path / "repo"
    committed_prereg(repo, prereg_doc())
    other = repo / "other.yaml"
    other.write_text((repo / "prereg.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    refusals = check_runnable(load_prereg(other), repo=repo, cache=False, runs_root=tmp_path / "runs")
    assert [r.split(":", 1)[0] for r in refusals] == ["dirty_tree"]


@pytest.mark.parametrize("change", [{"id": "../up"}, {"k": 0}, {"arms": {}}, {"split": "test"}, {"experiment": "x"},
                                    {"unknown_key": 1}, {"budgets": {"steps": 3}}, {"pilot": {"sd_between": 0.1}}])
def test_malformed_prereg_raises(change, tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump({**prereg_doc(), **change}), encoding="utf-8")
    with pytest.raises(PreregError):
        load_prereg(path)


def test_untracked_file_the_run_reads_is_dirty(tmp_path):
    """I3: an untracked golden YAML under gavel/ (which a dev experiment would load) refuses dirty_tree; an untracked
    file outside gavel/ and docs/prereg/ does not."""
    repo = tmp_path / "repo"
    path = committed_prereg(repo, prereg_doc())
    (repo / "scratch.txt").write_text("x", encoding="utf-8")
    assert check_runnable(load_prereg(path), repo=repo, cache=False, runs_root=tmp_path / "runs") == []
    extra = repo / "gavel" / "study" / "golden" / "dev_extra.yaml"
    extra.parent.mkdir(parents=True)
    extra.write_text("id: dev_extra\n", encoding="utf-8")
    refusals = check_runnable(load_prereg(path), repo=repo, cache=False, runs_root=tmp_path / "runs")
    assert [r.split(":", 1)[0] for r in refusals] == ["dirty_tree"] and "untracked" in refusals[0]


def test_wall_s_is_an_optional_budget(tmp_path):
    """I2: budgets may set wall_s (a positive number of seconds); absent, the bench's wall budget is unbounded."""
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(prereg_doc(budgets={"tokens": 100000, "wall_s": 3600})), encoding="utf-8")
    assert load_prereg(path).budgets == {"tokens": 100000, "wall_s": 3600}
    for bad in (0, -1, "x", True):
        path.write_text(yaml.safe_dump(prereg_doc(budgets={"tokens": 100000, "wall_s": bad})), encoding="utf-8")
        with pytest.raises(PreregError, match="budgets"):
            load_prereg(path)


def _write(tmp_path, **changes):
    drop = changes.pop("drop", ())
    return committed_prereg(tmp_path / "repo", {k: v for k, v in prereg_doc(**changes).items() if k not in drop})


@pytest.mark.parametrize("experiment", sorted(NO_MDE_EXPERIMENTS))
def test_no_mde_experiment_loads_and_runs_without_mde_keys(experiment, tmp_path):
    path = _write(tmp_path, experiment=experiment, drop=("pilot", "max_mde", "mde", "mde_interaction"))
    p = load_prereg(path)
    assert p.pilot is None and p.max_mde is None and mde_refusals(p, 27) == []
    assert check_runnable(p, repo=tmp_path / "repo", cache=False, runs_root=tmp_path / "runs") == []


def test_primary_still_needs_pilot_and_max_mde(tmp_path):
    with pytest.raises(PreregError, match="pilot"):
        load_prereg(_write(tmp_path, experiment="primary_2x2", drop=("pilot",)))
    with pytest.raises(PreregError, match="max_mde"):
        load_prereg(_write(tmp_path / "b", experiment="primary_2x2", drop=("max_mde",)))

"""Task 19: `gavel bench mde | seal | run | report | completeness` (M6 D15; F10, F11). Exit 0 ok, 2 refused."""

from __future__ import annotations

import json

import pytest
from fakes.study import PILOT, committed_prereg, fake_factory, heldout_root, mdes, prereg_doc

from gavel.cli.main import main
from gavel.study import golden
from gavel.study.golden import load_golden


def test_bench_mde_uses_planned_k(tmp_path, capsys):
    """F11: the MDEs printed are those at the prereg's k (5), not the pilot's (2), for the primary contrast and the
    interaction, over the prereg's tasks."""
    path = committed_prereg(tmp_path / "repo", prereg_doc(k=5))
    assert main(["bench", "mde", str(path)]) == 0
    out = capsys.readouterr().out
    primary, interaction = mdes(2, 5)
    at_pilot_k = mdes(2, PILOT["k"])
    assert f"mde {primary!r}" in out and f"mde_interaction {interaction!r}" in out
    assert repr(at_pilot_k[0]) not in out and "k=5" in out and "D-A" in out and "n_tasks=2" in out
    assert "stated mde matches" in out


def test_bench_mde_reports_a_stale_statement(tmp_path, capsys):
    path = committed_prereg(tmp_path / "repo", prereg_doc(k=5, mde=0.5))
    assert main(["bench", "mde", str(path)]) == 2
    assert "mde_mismatch" in capsys.readouterr().out


def test_bench_seal_writes_sealed_json(tmp_path, capsys):
    root = heldout_root(tmp_path)
    (root / golden.SEALED).write_text("{}", encoding="utf-8")
    assert main(["bench", "seal", "--root", str(root)]) == 0
    sealed = json.loads((root / golden.SEALED).read_text(encoding="utf-8"))
    assert sealed == golden.seal(root) and list(sealed) == ["ho_abstain.yaml"]
    assert [t.id for t in load_golden("heldout", root=root)] == ["ho_abstain"]
    assert "1 heldout" in capsys.readouterr().out


def test_bench_run_refusal_exits_2(tmp_path, capsys):
    path = committed_prereg(tmp_path / "repo", prereg_doc(owner_approved=""))
    argv = ["bench", "run", str(path), "--runs-dir", str(tmp_path / "runs"), "--repo", str(tmp_path / "repo")]
    assert main(argv) == 2
    assert "unapproved" in capsys.readouterr().out and not (tmp_path / "runs").exists()
    assert main([*argv, "--cache"]) == 2
    assert "cache" in capsys.readouterr().out


def test_bench_cli_output_escaped(tmp_path, capsys):
    """Every printed line passes through escape_text: a prereg's own text (here a profile name with terminal
    controls) is printed escaped, never raw."""
    path = committed_prereg(tmp_path / "repo", prereg_doc(profile="evil\x1b]0;title\x07\x9b"))
    argv = ["bench", "run", str(path), "--runs-dir", str(tmp_path / "runs"), "--repo", str(tmp_path / "repo")]
    assert main(argv) == 2
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\x9b" not in out
    assert "\\x1b" in out and "\\x9b" in out
    assert main(["bench", "mde", str(path)]) == 2
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\\x1b" in out



def test_bench_help_documents_exit_codes(capsys):
    """R38: 0 ok, 2 refused, and report's 1 when the stored results differ."""
    with pytest.raises(SystemExit):
        main(["bench", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "0 ok" in out and "2 refused" in out and "1 when the stored results.json differs" in out


def test_bench_run_failure_is_escaped_exit_2_and_keeps_the_lock(tmp_path, monkeypatch, capsys):
    """Minor 1: a run failure prints one escaped line (type and message), exits 2, never a raw traceback; a final
    says its FINAL.lock is kept. M6b D5: the preflight adapter builds, every cell's factory call then raises, so the
    third harness error in a row stops the final (harness_failing, the last error named) after the lock."""
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    repo, runs = tmp_path / "repo", tmp_path / "runs"
    doc = prereg_doc(id="t19-fail", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=2)
    path = committed_prereg(repo, doc)
    calls: list = []

    def broken(profile):
        calls.append(profile)
        if len(calls) == 1:
            return fake_factory()(profile)  # the preflight passes
        raise RuntimeError("adapter down\x1b[31m")

    monkeypatch.setattr("gavel.cli.bench.make_adapter", broken)
    assert main(["bench", "run", str(path), "--runs-dir", str(runs), "--repo", str(repo)]) == 2
    out = capsys.readouterr().out
    assert "harness_failing" in out and "RuntimeError: adapter down\\x1b[31m" in out
    assert "\x1b" not in out and "Traceback" not in out
    assert "FINAL.lock is kept" in out and (runs / "study" / "t19-fail" / "FINAL.lock").is_file()


def test_bench_mde_refuses_a_no_mde_experiment(tmp_path, capsys):
    doc = {k: v for k, v in prereg_doc(experiment="pilot").items() if k not in ("pilot", "max_mde")}
    assert main(["bench", "mde", str(committed_prereg(tmp_path / "repo", doc))]) == 2
    assert "refused: no_mde_experiment" in capsys.readouterr().out


def test_bench_pilot_prints_a_pasteable_block(tmp_path, capsys):
    import textwrap

    import yaml
    from fakes.study import fake_factory

    from gavel.study.prereg import load_prereg
    from gavel.study.runner import run_prereg

    doc = {k: v for k, v in prereg_doc(experiment="pilot", k=2).items() if k not in ("pilot", "max_mde")}
    p = load_prereg(committed_prereg(tmp_path / "repo", doc))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    assert main(["bench", "pilot", str(results)]) == 0
    out = capsys.readouterr().out
    block = yaml.safe_load(textwrap.dedent(out.split("pilot:\n", 1)[1]))
    assert set(block) == {"sd_between", "sd_within", "k", "sd_between_int", "sd_within_int"}
    assert block["sd_between_int"] is None and block["k"] == 2
    assert "# between_raw " in out and "# between_raw_int None" in out
    assert main(["bench", "pilot", str(tmp_path / "nowhere")]) == 2
    assert "refused:" in capsys.readouterr().out

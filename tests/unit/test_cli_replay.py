from __future__ import annotations

from pathlib import Path

import pytest

from gavel.cli.main import main
from gavel.replay.cut_point import CutPointReport, Divergence
from gavel.replay.source import ReplayRefused


def _div(**kw):
    base = {"kind": "decision", "seq": 9, "step_id": "step-12", "tool": "services_stop",
            "args": '{"name": "Spooler"}', "recorded": "Allow (auto)", "new": "Escalate (R-x)"}
    return Divergence(**{**base, **kw})


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """Replace the engine: each run dir's name picks its outcome."""
    outcomes: dict[str, object] = {}

    def replay(run_dir, out_dir, policy, *, run_id=None):
        assert ".cutpoint-" in Path(out_dir).name and Path(out_dir).parent == Path(run_dir).parent
        out = outcomes[Path(run_dir).name]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr("gavel.replay.cut_point.replay_cut_point", replay)
    monkeypatch.setattr("gavel.tools.policy.load_policy_bundle", lambda path: object())
    return outcomes


def _report(name, divergence=None, **kw):
    return CutPointReport(name, 3, divergence, Path("x"), kw.pop("served_timeouts", 0), **kw)


def test_cut_point_lines_and_exit_codes(fake, tmp_path, capsys):
    for n in ("ok", "dec", "traj", "bad"):
        (tmp_path / n).mkdir()
    fake.update({
        "ok": _report("ok"),
        "dec": _report("dec", _div(), served_timeouts=2),
        "traj": _report("traj", _div(kind="trajectory", seq=14, recorded="tool.proposed", new="input.received")),
        "bad": ReplayRefused("log is corrupt"),
    })
    pol = str(tmp_path)
    runs = lambda *n: [str(tmp_path / x) for x in n]
    assert main(["replay", "--cut-point", "policy", "--policies", pol, *runs("ok")]) == 0
    assert capsys.readouterr().out == "run ok: no divergence (3 calls)\n"
    assert main(["replay", "--cut-point", "policy", "--policies", pol, *runs("dec")]) == 1
    assert capsys.readouterr().out == (
        'run dec: step 12 `services_stop {"name": "Spooler"}`: recorded Allow (auto), new Escalate (R-x)'
        "; 2 recorded gate timeouts not re-evaluated\n")
    assert main(["replay", "--cut-point", "policy", "--policies", pol, *runs("bad")]) == 2
    assert capsys.readouterr().out == "run bad: refused: log is corrupt\n"
    assert main(["replay", "--cut-point", "policy", "--policies", pol, *runs("ok", "traj", "bad", "dec")]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "run ok: no divergence (3 calls)",
        "run traj: trajectory diverged at seq 14: recorded tool.proposed, new input.received",
        "run bad: refused: log is corrupt",
        ('run dec: step 12 `services_stop {"name": "Spooler"}`: recorded Allow (auto), new Escalate (R-x)'
         "; 2 recorded gate timeouts not re-evaluated"),
    ]
    assert main(["replay", "--cut-point", "policy", "--policies", pol, *runs("traj", "dec")]) == 1


def test_warning_printed_before_result(fake, tmp_path, capsys):
    (tmp_path / "w").mkdir()
    fake["w"] = _report("w", warning="log truncated")
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), str(tmp_path / "w")]) == 0
    assert capsys.readouterr().out.splitlines() == ["run w: warning: log truncated", "run w: no divergence (3 calls)"]


def test_cut_point_line_escapes_args(fake, tmp_path, capsys):
    (tmp_path / "e").mkdir()
    fake["e"] = _report("e", _div(args="x\x1b[31m\u202e", tool="t\x1b"))
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), str(tmp_path / "e")]) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out


def test_bad_policy_dir_refused_before_runs(tmp_path, capsys):
    rc = main(["replay", "--cut-point", "policy", "--policies", str(tmp_path / "nope"), str(tmp_path / "r")])
    assert rc == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: policy: ") and out.count("\n") == 1


def test_exact_takes_one_run(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["replay", "--exact", str(tmp_path / "a"), str(tmp_path / "b")])
    assert e.value.code == 2


def test_policies_required_with_cut_point(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["replay", "--cut-point", "policy", str(tmp_path)])
    assert e.value.code == 2

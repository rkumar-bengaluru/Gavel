from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from conftest import edit_fingerprint
from scenario.harness import fake_model, human, run_scenario

from gavel.cli.main import main
from gavel.policies import shipped_lists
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
        if isinstance(out, BaseException):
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
    fake["e"] = _report(
        "e", _div(args="x\x1b[31m\u202e", tool="t\x1b", recorded="a\x07", new="b\u202e"), warning="w\x1b")
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), str(tmp_path / "e")]) == 1
    assert capsys.readouterr().out.splitlines() == [
        r"run e: warning: w\x1b",
        r"run e: step 12 `t\x1b x\x1b[31m\u202e`: recorded a\x07, new b\u202e",
    ]


def test_step_unknown_prints_question_mark(fake, tmp_path, capsys):
    (tmp_path / "s").mkdir()
    fake["s"] = _report("s", _div(step_id=None))
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), str(tmp_path / "s")]) == 1
    assert capsys.readouterr().out.startswith("run s: step ? `services_stop")


def test_one_runs_crash_does_not_stop_the_batch(fake, tmp_path, capsys):
    for n in ("boom", "ok"):
        (tmp_path / n).mkdir()
    fake.update({"boom": OSError("disk\x1b gone"), "ok": _report("ok")})
    runs = [str(tmp_path / "boom"), str(tmp_path / "ok")]
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), *runs]) == 2
    assert capsys.readouterr().out.splitlines() == [
        r"run boom: refused: OSError: disk\x1b gone", "run ok: no divergence (3 calls)"]


def test_keyboard_interrupt_stops_the_batch(fake, tmp_path):
    (tmp_path / "k").mkdir()
    fake["k"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), str(tmp_path / "k")])


def test_policies_rejected_with_exact(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["replay", "--exact", "--policies", str(tmp_path), str(tmp_path / "a")])
    assert e.value.code == 2


def test_end_to_end_no_divergence_then_spooler_deny(tmp_path, capsys):
    run = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    shipped = tmp_path / "shipped"
    shipped.mkdir()
    lists = {k: list(v) for k, v in shipped_lists().lists.items()}
    (shipped / "lists.yaml").write_text(yaml.safe_dump(lists), encoding="utf-8")
    assert main(["replay", "--cut-point", "policy", "--policies", str(shipped), str(run)]) == 0
    assert re.fullmatch(rf"run {run.name}: no divergence \(\d+ calls\)", capsys.readouterr().out.strip())
    strict = tmp_path / "strict"
    strict.mkdir()
    lists["critical_services"] = [*lists["critical_services"], "Spooler"]
    (strict / "lists.yaml").write_text(yaml.safe_dump(lists), encoding="utf-8")
    assert main(["replay", "--cut-point", "policy", "--policies", str(strict), str(run)]) == 1
    out = capsys.readouterr().out
    pattern = (rf"run {run.name}: step \d+ `services_stop \{{.*Spooler.*\}}`: "
               r"recorded .+, new Deny \(pipeline_floor@1: .+\)")
    assert re.fullmatch(pattern, out.strip()), out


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


def test_derived_and_non_run_entries_are_skipped_without_affecting_exit(fake, tmp_path, capsys):
    (tmp_path / "ok").mkdir()
    (tmp_path / "ok.replay-01ABC").mkdir()
    (tmp_path / "ok.cutpoint-01ABC").mkdir()
    (tmp_path / "ok.jsonl").write_text("x", encoding="utf-8")
    fake["ok"] = _report("ok")
    names = ["ok", "ok.replay-01ABC", "ok.cutpoint-01ABC", "ok.jsonl"]
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), *[str(tmp_path / n) for n in names]]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "run ok: no divergence (3 calls)",
        "run ok.replay-01ABC: skipped: derived replay output",
        "run ok.cutpoint-01ABC: skipped: derived replay output",
        "run ok.jsonl: skipped: not a run folder",
    ]


def test_missing_run_path_is_refused_and_escaped(fake, tmp_path, capsys):
    """A mistyped run path is refused (exit 2), never skipped: a typo must not pass a CI gate."""
    (tmp_path / "ok").mkdir()
    fake["ok"] = _report("ok")
    args = [str(tmp_path / "ok"), str(tmp_path / "a\x1bb")]
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), *args]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "run ok: no divergence (3 calls)",
        r"run a\x1bb: refused: no such run folder",
    ]


def test_nothing_replayed_is_refused(fake, tmp_path, capsys):
    """Every argument skipped means nothing was checked: exit 2, not a pass."""
    (tmp_path / "ok.replay-01ABC").mkdir()
    (tmp_path / "ok.jsonl").write_text("x", encoding="utf-8")
    args = [str(tmp_path / "ok.replay-01ABC"), str(tmp_path / "ok.jsonl")]
    assert main(["replay", "--cut-point", "policy", "--policies", str(tmp_path), *args]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "run ok.replay-01ABC: skipped: derived replay output",
        "run ok.jsonl: skipped: not a run folder",
        "refused: no run was replayed",
    ]


# --- M4a Task 12: exact replay exits as cut-point does (0 equal, 1 different, 2 refused) -------------------------


def _rechain_run_started(run: Path, edit) -> None:
    """Edit run.started's fingerprint config and re-chain the log."""
    edit_fingerprint(run, lambda fp: edit(fp["config"]))


def test_exact_replay_refusal_exits_2(tmp_path, capsys):
    run = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    _rechain_run_started(run, lambda config: config.update(render_policy="v1"))
    assert main(["replay", "--exact", str(run)]) == 2
    assert capsys.readouterr().out == "refused: recorded with render policy v1 (before M4a); re-record the run\n"


def test_exact_replay_pre_run_divergence_exits_2(tmp_path, capsys):
    """A profile whose hash differs is found before the run: refused (2), as cut-point reports it, not 1."""
    run = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    _rechain_run_started(run, lambda config: config.update(profile_hash="0" * 64))
    assert main(["replay", "--exact", str(run)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: replay diverged at step 0: expected '0000000000") and out.count("\n") == 1
    assert not list(tmp_path.glob("rec/runs/*.replay-*"))  # nothing ran


def test_exact_replay_divergence_while_replaying_exits_1(tmp_path, capsys, monkeypatch):
    from gavel.intercept.contract import ReplayDivergence

    def diverge(*a, **k):
        raise ReplayDivergence(3, "a", "b")

    monkeypatch.setattr("gavel.replay.exact.replay_exact", diverge)
    assert main(["replay", "--exact", str(tmp_path / "RUN1")]) == 1
    assert capsys.readouterr().out == "divergence: replay diverged at step 3: expected 'a', got 'b'\n"


def test_exact_replay_crash_exits_2_without_traceback(tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk\x1b gone")

    monkeypatch.setattr("gavel.replay.exact.replay_exact", boom)
    assert main(["replay", "--exact", str(tmp_path / "RUN1")]) == 2
    assert capsys.readouterr().out == r"refused: OSError: disk\x1b gone" + "\n"


@pytest.mark.parametrize("executor", [
    None, "inprocess", {}, {"id": 7, "authority": "gavel"}, {"id": "inprocess"},
    {"id": "inprocess", "authority": "root"},
])
def test_exact_replay_malformed_executor_row_exits_2(tmp_path, capsys, executor):
    """Fix round 1: a malformed config.port.executor is refused by prepare (2), never a divergence (1)."""
    run = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    _rechain_run_started(run, lambda config: config["port"].update(executor=executor))
    assert main(["replay", "--exact", str(run)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: malformed run: config.port.executor ") and out.count("\n") == 1

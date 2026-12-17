"""M6b Task 3 (D5): harness errors are recorded cells of their own, three in a row stop the experiment, an
interrupted run stops it, the model is preflighted before any run, and `bench run --resume` continues a non-final
experiment. Faults are injected inside the run, through the FakeAdapter's `complete` (F1), as a real Ollama fault
or a Ctrl+C would arrive; one test keeps the factory-raise path. Generic data only (public repo)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import yaml
from fakes import arm_overrides
from fakes.study import allow_test_profile, committed_prereg, fake_factory, git, heldout_root, prereg_doc

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.events import read_events
from gavel.models import ollama_native
from gavel.models.base import ModelUnavailable
from gavel.models.profiles import load_profile
from gavel.study import golden
from gavel.study.cells import HARNESS_ERROR, RETIRED, cell_state
from gavel.study.prereg import PreregError, PreregRefused, load_prereg
from gavel.study.runner import RESULTS, build_results, cell_runs, run_prereg

T1, T2 = "abstain_starttype", "events_recent_errors"
# Cells run arm -> task -> seed: the n-th cell (1-based) is the factory's n-th call after the preflight's.
ORDER = [(a, t, s) for a in ("A", "B") for t in (T1, T2) for s in (100, 101)]


def _doc(**changes) -> dict:
    return prereg_doc(**{"id": "m6b-resume", "arms": {"A": arm_overrides("A"), "B": arm_overrides("B")},
                         "primary_contrast": "B-A", "k": 2, **changes})


def _setup(tmp_path: Path) -> tuple:
    repo = tmp_path / "repo"
    return load_prereg(committed_prereg(repo, _doc())), repo, tmp_path / "runs"


def _cell(results: Path, n: int) -> Path:
    arm, task, seed = ORDER[n - 1]
    return results / arm / task / str(seed)


def _run_ids(results: Path) -> dict[tuple, str]:
    return {(a, t, s): d.name for a, t, s, d in cell_runs(results)}


def _status(cell: Path) -> str | None:
    (run,) = [d for d in cell.iterdir() if (d / "events.jsonl").is_file()]
    events, _ = read_events(run / "events.jsonl")
    finished = [e for e in events if e.kind == kinds.RUN_FINISHED]
    return finished[-1].payload["status"] if finished else None


def test_errored_run_is_a_harness_error(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(complete_faults={2: ConnectionError("refused")}),
                         runs_root=runs, repo=repo)
    bad = _cell(results, 2)
    assert _status(bad) == "errored" and cell_state(bad) == "error"
    assert json.loads((bad / HARNESS_ERROR).read_text(encoding="utf-8")) == {"type": "ConnectionError",
                                                                             "message": "refused"}
    assert [n for n in range(1, 9) if cell_state(_cell(results, n)) == "finished"] == [1, 3, 4, 5, 6, 7, 8]
    doc = json.loads((results / RESULTS).read_bytes())
    assert doc["harness_errors"] == {"A": [[T1, 101]]}
    assert len(doc["rows"]) == 7 and ("A", T1, 101) not in {(r["arm"], r["task_id"], r["seed"]) for r in doc["rows"]}


def test_factory_raise_is_a_harness_error(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(factory_faults={2: RuntimeError("boom")}), runs_root=runs,
                         repo=repo)
    bad = _cell(results, 2)
    assert cell_state(bad) == "error"
    assert json.loads((bad / HARNESS_ERROR).read_text(encoding="utf-8")) == {"type": "RuntimeError", "message": "boom"}
    assert json.loads((results / RESULTS).read_bytes())["harness_errors"] == {"A": [[T1, 101]]}


def test_harness_error_message_is_cut(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(factory_faults={1: RuntimeError("x" * 5000)}),
                         runs_root=runs, repo=repo)
    assert json.loads((_cell(results, 1) / HARNESS_ERROR).read_text(encoding="utf-8"))["message"] == "x" * 2000


def test_three_errored_in_a_row_stop(tmp_path):
    p, repo, runs = _setup(tmp_path)
    faults = {n: ConnectionError("refused") for n in range(1, 9)}
    with pytest.raises(PreregRefused) as ei:
        run_prereg(p, adapter_factory=fake_factory(complete_faults=faults), runs_root=runs, repo=repo)
    assert ei.value.code == "harness_failing"
    results = runs / "study" / "m6b-resume"
    assert [cell_state(_cell(results, n)) for n in range(1, 5)] == ["error", "error", "error", "empty"]
    assert not _cell(results, 4).exists() and not (results / RESULTS).exists()


def test_a_finished_cell_resets_the_error_count(tmp_path):
    p, repo, runs = _setup(tmp_path)
    faults = {n: ConnectionError("refused") for n in (1, 2, 4, 5)}
    results = run_prereg(p, adapter_factory=fake_factory(complete_faults=faults), runs_root=runs, repo=repo)
    assert json.loads((results / RESULTS).read_bytes())["harness_errors"] == {"A": [[T1, 100], [T1, 101], [T2, 101]],
                                                                              "B": [[T1, 100]]}


def _interrupted(tmp_path: Path) -> tuple:
    """The 5th cell (B/t1/100) is interrupted inside its run: run_prereg raises KeyboardInterrupt."""
    p, repo, runs = _setup(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        run_prereg(p, adapter_factory=fake_factory(complete_faults={5: asyncio.CancelledError()}), runs_root=runs,
                   repo=repo)
    return p, repo, runs, runs / "study" / "m6b-resume"


def test_interrupted_run_stops_the_experiment(tmp_path):
    _p, _repo, _runs, results = _interrupted(tmp_path)
    assert _status(_cell(results, 5)) == "interrupted" and cell_state(_cell(results, 5)) == "partial"
    assert not _cell(results, 6).exists() and not (results / RESULTS).exists()
    assert [cell_state(_cell(results, n)) for n in range(1, 5)] == ["finished"] * 4


def test_resume_skips_finished_and_retires_the_rest(tmp_path):
    p, repo, runs, results = _interrupted(tmp_path)
    before = _run_ids(results)
    seen: list = []
    assert run_prereg(p, adapter_factory=fake_factory(seen), runs_root=runs, resume=True, repo=repo) == results
    assert len(seen) == 1 + 4  # the preflight, then cells 5 to 8 only
    after = _run_ids(results)
    assert {c: after[c] for c in before if c[0] == "A"} == {c: r for c, r in before.items() if c[0] == "A"}
    retired = results / RETIRED / "B" / T1 / "100-1"
    assert retired.is_dir() and _status(retired) == "interrupted"
    assert [cell_state(_cell(results, n)) for n in range(1, 9)] == ["finished"] * 8
    assert len(after) == 8 and not [c for c in cell_runs(results) if RETIRED in c[3].parts]
    doc = json.loads((results / RESULTS).read_bytes())
    assert doc["harness_errors"] == {} and len(doc["rows"]) == 8
    assert (results / RESULTS).read_bytes() == build_results(results)


def test_retire_takes_the_first_free_number(tmp_path):
    from gavel.study.cells import retire

    results = tmp_path / "results"
    for _ in range(2):
        cell = results / "A" / T1 / "100"
        cell.mkdir(parents=True)
        (cell / HARNESS_ERROR).write_text("{}", encoding="utf-8")
        moved = retire(results, cell)
        assert not cell.exists() and (moved / HARNESS_ERROR).is_file()
    assert sorted(d.name for d in (results / RETIRED / "A" / T1).iterdir()) == ["100-1", "100-2"]


def test_resume_refusals(tmp_path, monkeypatch):
    p, repo, runs, results = _interrupted(tmp_path)
    record = results / "prereg.json"
    original = record.read_bytes()

    def refused(prereg, code: str) -> None:
        seen: list = []
        with pytest.raises(PreregRefused) as ei:
            run_prereg(prereg, adapter_factory=fake_factory(seen), runs_root=runs, resume=True, repo=repo)
        assert ei.value.code == code, str(ei.value)
        assert seen == [] and not _cell(results, 6).exists() and record.read_bytes() == original

    edited = yaml.safe_load(p.path.read_text(encoding="utf-8"))
    edited["owner_approved"] = "owner, edited"
    other = tmp_path / "edited.yaml"
    other.write_text(yaml.safe_dump(edited, sort_keys=False), encoding="utf-8")
    refused(load_prereg(other), "resume_mismatch")

    first_pass = original
    doc = json.loads(original)
    doc["inputs"]["scenarios"][next(iter(doc["inputs"]["scenarios"]))] = "0" * 64  # as if a scenario changed
    record.write_text(json.dumps(doc), encoding="utf-8")
    original = record.read_bytes()
    refused(p, "live_files_changed")
    record.write_bytes(first_pass)
    original = first_pass

    (repo / "later.txt").write_text("a later commit\n", encoding="utf-8")
    git(repo, "add", "later.txt")
    git(repo, "commit", "-q", "-m", "later")
    refused(p, "resume_code_changed")

    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    final = load_prereg(committed_prereg(tmp_path / "final", prereg_doc(
        id="m6b-final", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=1)))
    seen: list = []
    with pytest.raises(PreregRefused) as ei:
        run_prereg(final, adapter_factory=fake_factory(seen), runs_root=runs, resume=True, repo=tmp_path / "final")
    assert ei.value.code == "resume_final" and seen == [] and not (runs / "study" / "m6b-final").exists()


def test_resume_retries_an_error_cell(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(complete_faults={2: ConnectionError("refused")}),
                         runs_root=runs, repo=repo)
    assert json.loads((results / RESULTS).read_bytes())["harness_errors"] == {"A": [[T1, 101]]}
    seen: list = []
    run_prereg(p, adapter_factory=fake_factory(seen), runs_root=runs, resume=True, repo=repo)
    assert len(seen) == 2  # the preflight and the one error cell
    assert (results / RETIRED / "A" / T1 / "101-1" / HARNESS_ERROR).is_file()
    assert cell_state(_cell(results, 2)) == "finished"
    doc = json.loads((results / RESULTS).read_bytes())
    assert doc["harness_errors"] == {} and len(doc["rows"]) == 8


def test_first_pass_records_the_git_sha(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=runs, repo=repo)
    head = git(repo, "rev-parse", "HEAD").strip()
    assert json.loads((results / "prereg.json").read_bytes())["git_sha"] == head


def test_preflight_refuses_before_any_run(tmp_path, monkeypatch):
    p, repo, runs = _setup(tmp_path)
    seen: list = []
    with pytest.raises(PreregRefused) as ei:
        run_prereg(p, adapter_factory=fake_factory(seen, preflight_error=ModelUnavailable("not pulled")),
                   runs_root=runs, repo=repo)
    assert ei.value.code == "model_unavailable" and "not pulled" in str(ei.value)
    assert len(seen) == 1 and not (runs / "study" / "m6b-resume").exists()
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    final = load_prereg(committed_prereg(tmp_path / "final", prereg_doc(
        id="m6b-final", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=1)))
    with pytest.raises(PreregRefused, match="model_unavailable"):
        run_prereg(final, adapter_factory=fake_factory(preflight_error=ModelUnavailable("down")), runs_root=runs)
    assert not (runs / "study" / "m6b-final" / "FINAL.lock").exists()
    assert not (runs / "study" / "m6b-final").exists()


def test_ollama_preflight_posts_show():
    sent: list[httpx.Request] = []
    status = [200]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status[0], json={} if status[0] == 200 else {"error": "model not found"})

    profile = load_profile("test-frontier")
    adapter = ollama_native.OllamaNative(profile, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert adapter.preflight() is None
    (req,) = sent
    assert req.method == "POST" and req.url.path == "/api/show" and json.loads(req.content) == {"model": profile.model}
    status[0] = 404
    with pytest.raises(ModelUnavailable, match="model not found"):
        adapter.preflight()
    assert len(sent) == 2


def test_underscore_arm_refused(tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(_doc(arms={"A": arm_overrides("A"), "_x": arm_overrides("B")},
                                        primary_contrast="A-_x"), sort_keys=False), encoding="utf-8")
    with pytest.raises(PreregError, match="_"):
        load_prereg(path)


def test_report_prints_harness_errors(tmp_path, capsys):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(complete_faults={2: ConnectionError("refused")}),
                         runs_root=runs, repo=repo)
    assert main(["bench", "report", str(results)]) == 0
    assert f"arm A: 1 harness error(s): {T1}/101" in capsys.readouterr().out
    evil = results / "A" / "x\u202ey" / "101"
    evil.parent.mkdir()
    _cell(results, 2).rename(evil)
    main(["bench", "report", str(results)])
    out = capsys.readouterr().out
    assert "arm A: 1 harness error(s): x\\u202ey/101" in out and "\u202e" not in out


def test_cli_interrupt_exits_130_and_resume_continues(tmp_path, monkeypatch, capsys):
    p, repo, runs = _setup(tmp_path)
    argv = ["bench", "run", str(p.path), "--runs-dir", str(runs), "--repo", str(repo)]
    monkeypatch.setattr("gavel.cli.bench.make_adapter", fake_factory(complete_faults={5: asyncio.CancelledError()}))
    allow_test_profile(monkeypatch)
    assert main(argv) == 130
    assert "gavel bench run --resume" in capsys.readouterr().out
    monkeypatch.setattr("gavel.cli.bench.make_adapter", fake_factory())
    assert main(argv) == 2 and "results_exist" in capsys.readouterr().out
    assert main([*argv, "--resume"]) == 0, capsys.readouterr().out
    assert len(json.loads((runs / "study" / "m6b-resume" / RESULTS).read_bytes())["rows"]) == 8


def _final(tmp_path: Path, monkeypatch, k: int = 3) -> tuple:
    """A go_no_go final on a test heldout root (one heldout task, arms A then D): base arm A runs first."""
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    repo = tmp_path / "final"
    p = load_prereg(committed_prereg(repo, prereg_doc(id="m6b-stop", experiment="go_no_go", split="heldout",
                                                      tasks=None, seed_base=1_000_000, k=k)))
    return p, repo, tmp_path / "runs", tmp_path / "runs" / "study" / "m6b-stop"


def test_report_of_a_final_stopped_harness_failing_shows_its_errors(tmp_path, monkeypatch, capsys):
    """I1 (a): three harness errors in the base arm stop the final before any base row exists; the report still
    refuses (no_base_rows), and prints the harness errors the owner's gate needs."""
    p, repo, runs, results = _final(tmp_path, monkeypatch)
    faults = {n: ConnectionError("refused") for n in (1, 2, 3)}
    with pytest.raises(PreregRefused, match="harness_failing"):
        run_prereg(p, adapter_factory=fake_factory(complete_faults=faults), runs_root=runs, repo=repo)
    assert main(["bench", "report", str(results)]) == 2
    out = capsys.readouterr().out
    assert "refused: no_base_rows" in out
    assert "arm A: 3 harness error(s): ho_abstain/1000000, ho_abstain/1000001, ho_abstain/1000002" in out


def test_report_of_a_final_interrupted_before_its_base_ran(tmp_path, monkeypatch, capsys):
    """I1 (a): Ctrl+C in the final's first cell: refused, and the partial cell is counted."""
    p, repo, runs, results = _final(tmp_path, monkeypatch, k=1)
    with pytest.raises(KeyboardInterrupt):
        run_prereg(p, adapter_factory=fake_factory(complete_faults={1: asyncio.CancelledError()}), runs_root=runs,
                   repo=repo)
    assert main(["bench", "report", str(results)]) == 2
    out = capsys.readouterr().out
    assert "refused: no_base_rows" in out and "arm A: 1 partial cell(s): ho_abstain/1000000" in out


def _interrupted_at_6(tmp_path: Path) -> Path:
    """The 6th cell (B/t1/101) is interrupted: B holds one finished cell (B/t1/100) and one interrupted run."""
    p, repo, runs = _setup(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        run_prereg(p, adapter_factory=fake_factory(complete_faults={6: asyncio.CancelledError()}), runs_root=runs,
                   repo=repo)
    return runs / "study" / "m6b-resume"


def test_interrupted_run_is_not_a_row(tmp_path, capsys):
    """I1 (b): the interrupted run is listed under partial_cells, never counted in n or in mean success."""
    results = _interrupted_at_6(tmp_path)
    assert _status(_cell(results, 6)) == "interrupted"
    doc = json.loads(build_results(results))
    assert {r["status"] for r in doc["rows"]} <= {"completed", "budget_exhausted", "halted", "refused"}
    assert len(doc["rows"]) == 5 and doc["aggregate"]["arms"]["B"]["n"] == 1
    assert doc["partial_cells"] == {"B": [[T1, 101]]} and doc["harness_errors"] == {}
    assert [c[:3] for c in cell_runs(results) if c[0] == "B"] == [("B", T1, 100)]
    assert main(["bench", "report", str(results)]) == 1  # no results.json was written: the run stopped
    assert f"arm B: 1 partial cell(s): {T1}/101" in capsys.readouterr().out


def test_cells_without_a_log_are_partial(tmp_path):
    """I1 (c): a cell dir made before its EventLog (empty, or holding a runs dir with no events.jsonl) does not make
    the results unreadable: it is a partial cell, sorted with the others."""
    results = _interrupted_at_6(tmp_path)
    (results / "B" / T2 / "100").mkdir(parents=True)
    (results / "B" / T2 / "101" / "01RUN").mkdir(parents=True)
    assert len(cell_runs(results)) == 5
    doc = json.loads(build_results(results))
    assert doc["partial_cells"] == {"B": [[T1, 101], [T2, 100], [T2, 101]]}
    assert build_results(results) == build_results(results)


def test_a_full_run_has_no_partial_cells(tmp_path):
    p, repo, runs = _setup(tmp_path)
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=runs, repo=repo)
    assert json.loads((results / RESULTS).read_bytes())["partial_cells"] == {}

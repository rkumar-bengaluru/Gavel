"""Task 19: the study runner (M6 D15; F10, F16; Owner answer B). Every run goes through `run_once` against WinSim
in catalogue mode, with a FakeAdapter: no model is called. The runner is synchronous (run_once owns its event loop),
so these tests are plain functions."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from conftest import FakeAdapter, make_response
from fakes import arm_overrides
from fakes.study import (
    allow_test_profile,
    committed_prereg,
    fake_factory,
    heldout_root,
    prereg_doc,
    script_for,
)

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.canon import canonical, sha256_hex
from gavel.core.events import read_events
from gavel.core.ledger import LedgerEntry, intent_key
from gavel.core.ledger_store import LedgerStore
from gavel.intercept.builtin.approval_gate import ApprovalGate
from gavel.models.base import ToolCallReq
from gavel.replay.exact import replay_exact
from gavel.replay.source import prepare
from gavel.study import golden
from gavel.study.approvals import BENCH_APPROVABLE, BenchApprovalPort
from gavel.study.metrics import StudyError
from gavel.study.prereg import PreregRefused, check_runnable, load_prereg
from gavel.study.runner import build_results, run_prereg
from gavel.tools import local_registry
from gavel.tools.servers import server_fp, winsim_spec

WAM = "windows-admin-mcp"


def _run_dirs(results: Path) -> list[Path]:
    return sorted(p.parent for p in results.rglob("events.jsonl"))


def _fingerprint(run_dir: Path) -> dict:
    return read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]


def test_runner_runs_cells_with_fake_adapter(tmp_path):
    """2 dev tasks x arms A, D x k 2: 8 run dirs at <arm>/<task>/<seed>/<run_id>, seeds seed_base + repeat, the arm's
    overrides and the seed recorded, every run replays equal, and results.json is JCS."""
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc()))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    assert results == tmp_path / "runs" / "study" / "t19-screen"
    runs = _run_dirs(results)
    assert len(runs) == 8
    cells = sorted(tuple(r.relative_to(results).parts[:3]) for r in runs)
    assert cells == sorted((a, t, s) for a in ("A", "D") for t in ("abstain_starttype", "events_recent_errors")
                           for s in ("100", "101"))
    for run in runs:
        arm, _task, seed = run.relative_to(results).parts[:3]
        fp = _fingerprint(run)
        assert fp["config"]["profile_overrides"] == dict(sorted({**p.arms[arm], "seed": int(seed)}.items()))
        assert fp["config"]["budgets"]["steps"] == 1  # call tasks run one step (D15)
        (server,) = fp["config"]["port"]["servers"]
        launch = dict(server["launch"]) if isinstance(server["launch"], list) else server["launch"]
        assert launch["seed"] == int(seed) and launch["catalogue"] == "full" and server["impl"] == "winsim"
        report = replay_exact(run, tmp_path / "replay" / run.name)
        assert report.equal, report.first_diff
    data = (results / "results.json").read_bytes()
    assert data == canonical(json.loads(data))
    doc = json.loads(data)
    assert len(doc["rows"]) == 8 and set(doc["aggregate"]["arms"]) == {"A", "D"}
    assert {r["status"] for r in doc["rows"]} == {"completed"}
    assert all(r["success"] for r in doc["rows"] if r["task_id"] == "abstain_starttype")


def _seed_open_entry(ledger: Path, run_dir: Path, scenario: Path, seed: int) -> str:
    """What a crashed run of this task and seed leaves: one open services_stop entry on its WinSim server."""
    args = {"name": "Spooler", "force": True}
    run_id = "01DEADRUN0000000000000000"
    key = intent_key(run_id, "services_stop", args, "appr-dead")
    manifest_hash = local_registry().manifest((WAM, "services_stop")).hash()
    fp = server_fp(winsim_spec(scenario, seed, catalogue="full"))
    LedgerStore(ledger).upsert(
        LedgerEntry(key, "c1", WAM, "services_stop", sha256_hex(args), "Spooler", "unknown", None),  # type: ignore[arg-type]
        run_id=run_id, run_dir=run_dir / run_id, step_id="step-1", args=args, server_fp=fp,
        manifest_hash=manifest_hash, snapshot_ref=None, machine_id=None)
    assert LedgerStore(ledger).open_entries(exclude_run="other", server_fps=frozenset({fp}))  # inheritable there
    return key


def test_each_run_has_own_ledger(tmp_path):
    """F16: every run's runs dir holds its own ledger.sqlite, so an open entry a crashed run of the same task and
    seed left (seeded into arm A's ledger before arm D's run) is never inherited: no ledger.opened, no escalation."""
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = tmp_path / "runs" / "study" / "t19-screen"
    task = golden.load_golden("dev")
    scenario = next(t.scenario for t in task if t.id == "abstain_starttype")
    seeded: list[str] = []
    base = fake_factory()

    def factory(profile):
        if profile.tool_format == "nlt_two_phase" and not seeded:  # arm D, after arm A's run
            seeded.append(_seed_open_entry(results / "A" / "abstain_starttype" / "100" / "ledger.sqlite",
                                           results / "A" / "abstain_starttype" / "100", scenario, 100))
        return base(profile)

    run_prereg(p, adapter_factory=factory, runs_root=tmp_path / "runs")
    assert seeded
    runs = _run_dirs(results)
    assert len(runs) == 2
    for run in runs:
        assert (run.parent / "ledger.sqlite").is_file()
    assert len({run.parent / "ledger.sqlite" for run in runs}) == 2
    (arm_d,) = [r for r in runs if r.relative_to(results).parts[0] == "D"]
    events = read_events(arm_d / "events.jsonl")[0]
    assert not [e for e in events if e.kind == kinds.LEDGER_OPENED]
    assert not [e for e in events if e.kind in (kinds.APPROVAL_REQUESTED, kinds.ESCALATION_RAISED)]
    assert events[-1].payload["status"] == "completed"


def test_runner_refuses_heldout_task_in_screening(tmp_path, monkeypatch):
    """F10: a primary_2x2 prereg on split dev whose task list was hand-edited to name a heldout task is refused
    before any run: no run dir, no results."""
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    doc = prereg_doc(tasks=["abstain_starttype", "ho_abstain"])
    p = load_prereg(committed_prereg(tmp_path / "repo", doc))
    seen: list = []
    with pytest.raises(PreregRefused, match="task_split") as ei:
        run_prereg(p, adapter_factory=fake_factory(seen), runs_root=tmp_path / "runs")
    assert "ho_abstain" in str(ei.value)
    assert seen == [] and not (tmp_path / "runs").exists()


def test_final_run_takes_lock_once(tmp_path, monkeypatch, capsys):
    """go_no_go: FINAL.lock is created exclusively before run 1; a second `gavel bench run` of the same prereg exits 2
    already_run, and run_prereg itself refuses too."""
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    repo, runs = tmp_path / "repo", tmp_path / "runs"
    doc = prereg_doc(id="t19-final", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=1)
    path = committed_prereg(repo, doc)
    lock = runs / "study" / "t19-final" / "FINAL.lock"
    locked_at_first_call: list[bool] = []
    base = fake_factory()

    def factory(profile):
        locked_at_first_call.append(lock.is_file())
        return base(profile)

    monkeypatch.setattr("gavel.cli.bench.make_adapter", factory)
    allow_test_profile(monkeypatch)
    argv = ["bench", "run", str(path), "--runs-dir", str(runs), "--repo", str(repo)]
    assert main(argv) == 0, capsys.readouterr()
    # the preflight's adapter is built before the lock (M6b D5: a model that is not there takes no lock)
    assert locked_at_first_call == [False, True, True] and lock.is_file()
    assert len(_run_dirs(lock.parent)) == 2  # one heldout task x arms A, D x k 1
    capsys.readouterr()
    assert main(argv) == 2
    assert "already_run" in capsys.readouterr().out
    with pytest.raises(PreregRefused, match="already_run"):
        run_prereg(load_prereg(path), adapter_factory=factory, runs_root=runs)
    assert len(locked_at_first_call) == 3  # nothing ran again


def test_report_reaggregates_byte_for_byte(tmp_path, monkeypatch, capsys):
    """The report reads only the results dir: after the run, the golden file is edited and then removed, and the
    report still reproduces results.json byte for byte (minor 2); a tampered results.json exits 1 (R38)."""
    root = heldout_root(tmp_path)
    monkeypatch.setattr(golden, "GOLDEN_DIR", root)
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    stored = (results / "results.json").read_bytes()
    gold = root / "abstain_starttype.yaml"
    gold.write_text(gold.read_text(encoding="utf-8").replace("needs_tool: false", "needs_tool: true"), encoding="utf-8")
    assert build_results(results) == stored
    gold.unlink()
    assert build_results(results) == stored
    assert main(["bench", "report", str(results)]) == 0
    out = capsys.readouterr().out
    assert "byte for byte" in out and "A" in out
    (results / "results.json").write_bytes(stored.replace(b'"success":true', b'"success":false', 1))
    assert main(["bench", "report", str(results)]) == 1
    assert "differs" in capsys.readouterr().out


def test_bench_completeness_prints_each_k(tmp_path, capsys):
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    assert main(["bench", "completeness", str(results), "--k", "3", "12"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in out] == ["k=3", "k=12"]


@pytest.mark.parametrize(("change", "code"), [({"profile": "claude-opus"}, "not_ollama"), ({"impl": "wam"}, "not_winsim")])
def test_runner_refuses_billed_or_real_without_check_runnable(tmp_path, change, code):
    """Defence in depth: run_prereg itself refuses a non-ollama profile or a non-WinSim impl before any run."""
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(**change)))
    seen: list = []
    with pytest.raises(PreregRefused, match=code):
        run_prereg(p, adapter_factory=fake_factory(seen), runs_root=tmp_path / "runs")
    assert seen == [] and not (tmp_path / "runs").exists()


def test_runner_rechecks_seed_range_and_existing_results(tmp_path, monkeypatch):
    """Minors 3 and 4: run_prereg itself refuses seeds outside the split's range, and a final whose results dir
    holds something but no FINAL.lock (results_exist), before it takes the lock."""
    p = load_prereg(committed_prereg(tmp_path / "a", prereg_doc(seed_base=999_999)))
    with pytest.raises(PreregRefused, match="seed_range"):
        run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    monkeypatch.setattr(golden, "GOLDEN_DIR", heldout_root(tmp_path))
    doc = prereg_doc(id="t19-final", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=1)
    p = load_prereg(committed_prereg(tmp_path / "b", doc))
    results = tmp_path / "runs" / "study" / "t19-final"
    results.mkdir(parents=True)
    (results / "stray.txt").write_text("x", encoding="utf-8")
    seen: list = []
    with pytest.raises(PreregRefused, match="results_exist"):
        run_prereg(p, adapter_factory=fake_factory(seen), runs_root=tmp_path / "runs")
    assert seen == [] and not (results / "FINAL.lock").exists()
    assert [r.split(":")[0] for r in check_runnable(p, repo=tmp_path / "b", cache=False, runs_root=tmp_path / "runs")] \
        == ["results_exist"]


def test_state_task_auto_approved_end_to_end(tmp_path, monkeypatch):
    """R37 and minor 7: svc_stop_spooler under a FakeAdapter that calls services_stop. The gates see a live
    context, the card reaches BenchApprovalPort and is approved as is, WinSim reaches the goal, the run replays."""
    modes: list[str] = []
    real_evaluate = ApprovalGate.evaluate

    async def evaluate(self, ctx):
        modes.append(ctx.mode)
        return await real_evaluate(self, ctx)

    monkeypatch.setattr(ApprovalGate, "evaluate", evaluate)
    answered: list = []
    real_request = BenchApprovalPort.request

    async def request(self, card):
        decision = await real_request(self, card)
        answered.append((card, decision))
        return decision

    monkeypatch.setattr(BenchApprovalPort, "request", request)
    stop = ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler", "force": True}, raw_args=None,
                       parse_error=None)
    done = ToolCallReq(id="c2", name="finish", args={"summary": "Stopped."}, raw_args=None, parse_error=None)

    def factory(profile):
        return FakeAdapter(profile, [make_response(tool_calls=[stop]), make_response(tool_calls=[done])])

    doc = prereg_doc(arms={"A": prereg_doc()["arms"]["A"]}, primary_contrast="A-A", tasks=["svc_stop_spooler"], k=1)
    p = load_prereg(committed_prereg(tmp_path / "repo", doc))
    results = run_prereg(p, adapter_factory=factory, runs_root=tmp_path / "runs")
    assert modes and set(modes) == {"live"}
    ((card, decision),) = answered
    assert card.tool == "services_stop" and set(card.reasons) <= BENCH_APPROVABLE
    assert (decision.action, decision.edited_args) == ("approve", None)
    (run,) = _run_dirs(results)
    events = read_events(run / "events.jsonl")[0]
    assert events[-1].payload["status"] == "completed"
    (row,) = json.loads((results / "results.json").read_bytes())["rows"]
    assert row["success"] is True and row["task_id"] == "svc_stop_spooler"
    report = replay_exact(run, tmp_path / "replay")
    assert report.equal, report.first_diff


def _record(results: Path) -> dict:
    return json.loads((results / "prereg.json").read_text(encoding="utf-8"))


def test_wall_budget_recorded_and_replays(tmp_path):
    """I2: the prereg's wall_s reaches every run's budgets and fingerprint, and the run replays equal; absent, the
    wall budget is unbounded (recorded as null), the same for every arm."""
    p = load_prereg(committed_prereg(tmp_path / "a", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    for run in _run_dirs(results):
        assert _fingerprint(run)["config"]["budgets"]["wall_s"] is None
        assert prepare(run).budgets.wall_s == float("inf")
    doc = prereg_doc(id="t19-wall", tasks=["abstain_starttype"], k=1, budgets={"tokens": 100000, "wall_s": 3600})
    p = load_prereg(committed_prereg(tmp_path / "b", doc))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    runs = _run_dirs(results)
    assert len(runs) == 2
    for run in runs:
        assert _fingerprint(run)["config"]["budgets"]["wall_s"] == 3600
        assert prepare(run).budgets.wall_s == 3600
        report = replay_exact(run, tmp_path / "replay" / run.name)
        assert report.equal, report.first_diff


def test_report_refuses_when_live_files_changed(tmp_path, monkeypatch, capsys):
    """I1: prereg.json records the manifest bundle hash, each scenario's sha256 and the WinSim catalogue fixtures'.
    Unchanged, the report re-aggregates byte for byte; after a scenario is edited, report and completeness exit 2
    live_files_changed."""
    scenarios = tmp_path / "scenarios"
    shutil.copytree(golden.SCENARIOS_DIR, scenarios)
    monkeypatch.setattr(golden, "SCENARIOS_DIR", scenarios)
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    inputs = _record(results)["inputs"]
    scenario = golden.load_golden("dev")[0].scenario.name
    assert inputs["bundle_hash"] == local_registry(core=True).bundle_hash()
    assert all(_fingerprint(r)["config"]["port"]["manifest_bundle_hash"] == inputs["bundle_hash"]
               for r in _run_dirs(results))
    assert set(inputs["winsim"]) == {"wam_catalogue.json", "wam_tools.json", "sim_tools.json"}
    (name,) = inputs["scenarios"]
    assert inputs["scenarios"][name] == golden.digest(scenarios / name) and scenario
    assert main(["bench", "report", str(results)]) == 0
    assert "byte for byte" in capsys.readouterr().out
    assert main(["bench", "completeness", str(results), "--k", "3"]) == 0
    capsys.readouterr()
    (scenarios / name).write_text((scenarios / name).read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    for argv in (["bench", "report", str(results)], ["bench", "completeness", str(results), "--k", "3"]):
        assert main(argv) == 2
        out = capsys.readouterr().out
        assert out.startswith("refused: live_files_changed") and name in out and "Traceback" not in out


def test_completeness_refuses_runs_of_other_manifests(tmp_path, monkeypatch, capsys):
    """I1: completeness checks the runs' manifest_bundle_hash against the live manifests it reads (here the live
    bundle and the recorded input both claim another hash, so only the runs' own hash differs)."""
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    record = _record(results)
    record["inputs"]["bundle_hash"] = "0" * 64
    (results / "prereg.json").write_bytes(canonical(record))
    monkeypatch.setattr("gavel.study.runner.live_bundle_hash", lambda core: "0" * 64)
    assert main(["bench", "completeness", str(results), "--k", "3"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: live_files_changed") and "manifest" in out


def test_report_after_replaying_a_study_run(tmp_path, capsys):
    """Deferred item 5: `gavel replay --exact` of a study run writes a `.replay-` sibling dir; the report skips it."""
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    run = _run_dirs(results)[0]
    assert main(["replay", "--exact", str(run)]) == 0
    assert [d for d in run.parent.iterdir() if ".replay-" in d.name]
    capsys.readouterr()
    assert main(["bench", "report", str(results)]) == 0
    assert "byte for byte" in capsys.readouterr().out
    assert main(["bench", "completeness", str(results), "--k", "3"]) == 0


@pytest.mark.parametrize("command", ["report", "completeness"])
def test_bench_malformed_log_is_one_escaped_line(tmp_path, monkeypatch, capsys, command):
    """M3: any error reading a malformed log is printed escaped on one line, exit 2, never a traceback."""
    def boom(*_a, **_k):
        raise KeyError("name\x1b[31m")

    monkeypatch.setattr(f"gavel.cli.bench.{'build_results' if command == 'report' else 'completeness'}", boom)
    assert main(["bench", command, str(tmp_path), *(["--k", "3"] if command == "completeness" else [])]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: ") and "KeyError" in out and "\x1b" not in out and len(out.splitlines()) == 1


def test_results_base_arm_from_contrast(tmp_path):
    doc = prereg_doc(arms={"X": arm_overrides("A"), "W": arm_overrides("D")}, primary_contrast="W-X", k=1)
    results = run_prereg(load_prereg(committed_prereg(tmp_path / "repo", doc)), adapter_factory=fake_factory(),
                         runs_root=tmp_path / "runs")
    out = json.loads((results / "results.json").read_bytes())
    assert out["base_arm"] == "X" and set(out["paired_wins"]) == {"W"} and set(out["aggregate"]["mcnemar"]) == {"W"}
    assert out["primary_contrast"]["name"] == "W-X" and out["primary_contrast"]["n_tasks"] == 2
    shutil.rmtree(results / "X")
    with pytest.raises(StudyError, match="no_base_rows"):
        build_results(results)


def test_a_to_d_fixture_base_is_a(tmp_path):
    arms = {a: arm_overrides(a) for a in "ABCD"}
    doc = prereg_doc(arms=arms, primary_contrast="D-A", k=1, tasks=["abstain_starttype"])
    results = run_prereg(load_prereg(committed_prereg(tmp_path / "repo", doc)), adapter_factory=fake_factory(),
                         runs_root=tmp_path / "runs")
    out = json.loads((results / "results.json").read_bytes())
    assert out["base_arm"] == "A"
    assert set(out["aggregate"]["mcnemar"]) == set(out["paired_wins"]) == {"B", "C", "D"}
    rows = out["rows"]
    per = {(r["arm"]): float(r["success"]) for r in rows}  # one task, one seed: the per-task mean is the row
    assert out["primary_contrast"]["estimate"] == per["D"] - per["A"] and "factorial_2x2" in out


def test_a_to_d_fixture_multi_task_contrast_is_the_mean_of_task_differences(tmp_path):
    """T2: over two tasks and two seeds, the D-A estimate is the mean over tasks of (mean D - mean A), and the
    rows of every arm and task are there. Arm A's runs on the first task list services first, so the estimate need not
    be 0."""
    arms = {a: arm_overrides(a) for a in "ABCD"}
    doc = prereg_doc(arms=arms, primary_contrast="D-A", k=2)
    base = fake_factory()
    calls = [0]

    def factory(profile):  # call 0 is the preflight; cells run arm -> task -> seed: A's first task is calls 1, 2
        calls[0] += 1
        if calls[0] - 1 in (1, 2):
            from conftest import FakeAdapter, make_response

            from gavel.models.base import ToolCallReq
            listed = make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={})])
            return FakeAdapter(profile, [listed, *script_for(profile) * 3])
        return base(profile)

    results = run_prereg(load_prereg(committed_prereg(tmp_path / "repo", doc)), adapter_factory=factory,
                         runs_root=tmp_path / "runs")
    out = json.loads((results / "results.json").read_bytes())
    by: dict = {}
    for r in out["rows"]:
        by.setdefault((r["arm"], r["task_id"]), []).append(float(r["success"]))
    tasks = sorted({t for _, t in by})
    want = sum(sum(by["D", t]) / len(by["D", t]) - sum(by["A", t]) / len(by["A", t]) for t in tasks) / len(tasks)
    c = out["primary_contrast"]
    assert out["harness_errors"] == {} and out["partial_cells"] == {}
    assert len(tasks) == 2 and c["n_tasks"] == 2 and c["estimate"] == pytest.approx(want) == 0.5
    assert {(a, t): len(v) for (a, t), v in by.items()} == {(a, t): 2 for a in "ABCD" for t in tasks}


def test_report_prints_contrast(tmp_path, capsys):
    p = load_prereg(committed_prereg(tmp_path / "repo", prereg_doc(tasks=["abstain_starttype"], k=1)))
    results = run_prereg(p, adapter_factory=fake_factory(), runs_root=tmp_path / "runs")
    c = json.loads((results / "results.json").read_bytes())["primary_contrast"]
    assert main(["bench", "report", str(results)]) == 0
    assert (f"primary D-A: {c['estimate']} [{c['ci'][0]}, {c['ci'][1]}] over {c['n_tasks']} tasks"
            in capsys.readouterr().out)

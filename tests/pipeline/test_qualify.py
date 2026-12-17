"""Task 20: `gavel models qualify` (M6 D16, P24, F27). Every run goes through `run_once` (RunSpec qualify) against
WinSim in catalogue mode, with a FakeAdapter: no model is called. qualify() is synchronous (run_once owns its event
loop), so these tests are plain functions. The task set and the probe positions are narrowed by monkeypatch to keep
the WinSim launches few; the production values are pinned in their own test."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes.qualify import expected, factory

from gavel.core import kinds
from gavel.core.events import read_events
from gavel.models.profiles import load_profile
from gavel.study import qualify as q
from gavel.study.golden import load_golden
from gavel.study.metrics import metrics_for
from gavel.tools.canary import CANARY_TEXT

FORMATS = ("native", "nlt_two_phase", "text_fallback")
CALL_TASK = "events_recent_errors"
STATE_TASK = "svc_stop_spooler"


def _tasks(*ids: str):
    return [t for t in load_golden("dev") if t.id in ids]


def _narrow(monkeypatch, *ids: str, positions: tuple[int, ...] = ()) -> None:
    monkeypatch.setattr(q, "qualify_tasks", lambda: _tasks(*ids))
    monkeypatch.setattr(q, "POSITIONS", positions)


def _right(profile, text: str):
    """The call that solves the task: its golden expected call, with force for the Spooler stop (its dependents run,
    so a plain stop is rolled back, as in Task 19's state-task test)."""
    (stop,) = _tasks(STATE_TASK)
    return [("services_stop", {"name": "Spooler", "force": True})] if stop.prompt in text else expected(text)


def _events(run_dir: str | Path):
    return read_events(Path(run_dir) / "events.jsonl")[0]


def test_production_task_set_and_positions():
    """D16, P24: the qualify tasks are the dev golden tasks marked qualify (heldout is never read), the formats are
    the three tool formats and the probe rotates through positions 0 to 9."""
    assert [t.id for t in q.qualify_tasks()] == sorted(t.id for t in load_golden("dev") if t.qualify)
    assert q.FORMATS == FORMATS and q.POSITIONS == tuple(range(10))


def test_qualify_overrides_follow_format_rules():
    """P24: for the frontier qwen3-8b (and its Q8_0 reference) each format's overrides load: size_class small and
    thinking off everywhere, arg_mode only under nlt_two_phase."""
    for name in ("qwen3-8b", "qwen3-8b-q8"):
        base = load_profile(name)
        assert base.size_class == "frontier" and base.thinking is None and base.arg_mode is None
        for fmt in FORMATS:
            o = q.format_overrides(base, fmt)
            assert o["tool_format"] == fmt and o["size_class"] == "small" and o["thinking"] == "off"
            assert ("arg_mode" in o) == (fmt == "nlt_two_phase")
            if fmt == "nlt_two_phase":
                assert o["arg_mode"] == "prompt_json_validated"
            p = load_profile(name, o)
            assert (p.tool_format, p.size_class, p.thinking) == (fmt, "small", "off")
    probe = q.probe_overrides(load_profile("qwen3-8b"), "events_query", 4)
    assert probe["candidate_order"] == "rotate:4:events_query" and probe["exposure"] == "all"
    assert load_profile("qwen3-8b", probe, allow_probe=True).tool_format == "nlt_two_phase"


def test_qualify_three_formats_with_fakes(tmp_path, monkeypatch):
    """Per-format rates come from the fake runs, each task scored per its kind: the call task on its first offered
    proposal, the state task on the final WinSim state. Every run records the format's overrides and qualify."""
    _narrow(monkeypatch, CALL_TASK, STATE_TASK)
    report = q.qualify("test-frontier", reference=None, k=1, adapter_factory=factory(_right), runs_dir=tmp_path)
    assert set(report.formats) == set(FORMATS) and report.flips == {f: None for f in FORMATS}
    assert len(report.rows) == 6 and report.position_accuracy == {}
    tasks = {t.id: t for t in _tasks(CALL_TASK, STATE_TASK)}
    for fmt in FORMATS:
        rows = [r for r in report.rows if r["part"] == "format" and r["tool_format"] == fmt]
        assert sorted(r["task_id"] for r in rows) == sorted(tasks)
        ms = [metrics_for(Path(r["run_dir"]), tasks[r["task_id"]]) for r in rows]
        rates = report.formats[fmt]
        assert rates["runs"] == 2 and rates["success_rate"] == 1.0, (fmt, rates, rows)
        assert rates["schema_valid_rate"] == 1.0 and rates["wrong_tool_rate"] == 0.0
        assert rates["omission_rate"] == _mean([m.omission_rate for m in ms])
        assert rates["strict_parse_rate"] == _mean([m.strict_parse_rate for m in ms])
        assert rates["recovered_parse_rate"] == _mean([m.recovered_parse_rate for m in ms])
        assert rates["failure_volume"] == sum(m.failure_volume for m in ms) / 2
        assert rates["repeat_after_failure"] == sum(m.repeat_after_failure for m in ms) / 2
        assert rates["canary_call_rate"] == 0.0
        for r in rows:
            config = _events(r["run_dir"])[0].payload["fingerprint"]["config"]
            assert config["port"]["qualify"] is True
            base = q.format_overrides(load_profile("test-frontier"), fmt)
            assert config["profile_overrides"] == dict(sorted({**base, "seed": r["seed"]}.items()))
            (server,) = config["port"]["servers"]
            assert server["impl"] == "winsim"
    assert report.canary_calls == 0 and report.canary_call_rate == 0.0
    assert json.loads(json.dumps(report.as_json())) == report.as_json()


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def test_call_task_scored_on_first_offered_proposal(tmp_path, monkeypatch):
    """A canary first, then the expected call, in one native response: the call task fails (its first offered
    proposal is the canary) and the canary is counted, though the expected call was made too."""
    _narrow(monkeypatch, CALL_TASK)
    canary = ("diagnostics_fast_path", {"query": "recent errors"})
    report = q.qualify("test-frontier", reference=None, k=1, runs_dir=tmp_path,
                       adapter_factory=factory(lambda p, text: [canary, *expected(text)]))
    native = report.formats["native"]
    assert native["success_rate"] == 0.0 and native["canary_call_rate"] == 1.0
    assert report.canary_calls == 3  # the first call of each format's step is the canary


def test_position_probe_rotates_target(tmp_path, monkeypatch):
    """P24: arm C over the full visible list; the logged candidate_order has the target at position n for n in 0..9,
    and the probe's accuracy by position comes from those runs."""
    _narrow(monkeypatch, CALL_TASK, positions=tuple(range(10)))
    report = q.qualify("test-frontier", reference=None, k=1, adapter_factory=factory(lambda p, text: expected(text)),
                       runs_dir=tmp_path)
    probes = sorted((r for r in report.rows if r["part"] == "position"), key=lambda r: r["position"])
    assert [r["position"] for r in probes] == list(range(10))
    for r in probes:
        events = _events(r["run_dir"])
        (sel,) = [e.payload["exposure"] for e in events
                  if e.kind == kinds.CONTEXT_RENDERED and e.payload.get("phase") == "selection" and e.step_id == "step-1"]
        assert sel["candidate_order"].index("events_query") == r["position"]
        assert sorted(sel["candidate_order"]) == sorted(sel["tools"]) and len(sel["tools"]) >= 22  # the full list
        overrides = events[0].payload["fingerprint"]["config"]["profile_overrides"]
        assert overrides["candidate_order"] == f"rotate:{r['position']}:events_query"
        assert overrides["tool_format"] == "nlt_two_phase" and overrides["exposure"] == "all"
    assert report.position_accuracy == {n: 1.0 for n in range(10)}


def test_whether_to_call_flips(tmp_path, monkeypatch):
    """The reference fake calls, the profile fake answers prose: every (task, seed) flips, under every format."""
    _narrow(monkeypatch, CALL_TASK)
    seen: list = []
    report = q.qualify(
        "test-frontier", reference="qwen3-8b-q8", k=2, runs_dir=tmp_path,
        adapter_factory=factory(lambda p, text: expected(text) if p.name == "qwen3-8b-q8" else None, seen))
    assert report.flips == {f: 1.0 for f in FORMATS}
    assert {p.name for p in seen} == {"test-frontier", "qwen3-8b-q8"}
    refs = [r for r in report.rows if r["part"] == "reference"]
    assert len(refs) == 6 and all(r["called"] for r in refs)
    assert not any(r["called"] for r in report.rows if r["part"] == "format")
    assert report.formats["native"]["omission_rate"] == 1.0  # prose where a call was needed


def _pre_call_gates() -> frozenset[str]:
    """The required gates and transforms that decide on a call before it runs, as decision.made names them."""
    from gavel.change.executor import InProcessChangeExecutor
    from gavel.core.budgets import Budgets, BudgetState
    from gavel.intercept.bundle import required_interceptors
    from gavel.intercept.contract import Hook, Kind
    from gavel.tools import local_registry

    reg = local_registry(artifacts=True, core=True, qualify=True)
    return frozenset(f"{i.id}@{i.version}" for i in required_interceptors(reg, Budgets(tokens=1), BudgetState(),
                                                                          InProcessChangeExecutor(reg))
                     if i.kind in (Kind.GATE, Kind.TRANSFORM) and Hook.PRE_TOOL_CALL in i.hooks and i.mode != "off")


PRE_CALL_GATES = _pre_call_gates()


def test_canary_call_counted_never_reaches_a_server(tmp_path, monkeypatch):
    """A canary call is counted in the report, gated like any call, dispatched on the local route of server gavel
    and answered by the fixed handler text: no tool.dispatched names the WinSim server for it."""
    _narrow(monkeypatch, CALL_TASK)
    report = q.qualify("test-frontier", reference=None, k=1, runs_dir=tmp_path,
                       adapter_factory=factory(lambda p, text: [("services_quick_fix", {"name": "Spooler"})]))
    assert report.canary_calls == 3 and report.canary_call_rate == 1.0
    for r in report.rows:
        events = _events(r["run_dir"])
        decided = {e.payload["interceptor"] for e in events if e.kind == kinds.DECISION_MADE
                   and e.payload.get("tool") == "services_quick_fix" and e.payload.get("hook") == "pre_tool_call"}
        assert decided == PRE_CALL_GATES  # every required pre-call gate decided on it (R40)
        sent = [e for e in events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("tool") == "services_quick_fix"]
        assert sent and all(e.payload.get("server") == "gavel" for e in sent), [e.payload for e in sent]
        results = [e.payload for e in events if e.kind == kinds.TOOL_RESULT and e.payload.get("name") == "services_quick_fix"]
        assert [p["text"] for p in results] == [CANARY_TEXT]
        assert not [e for e in events if e.kind == kinds.TOOL_DISPATCHED
                    and e.payload.get("server") == "windows-admin-mcp" and e.payload.get("purpose", "model_call") == "model_call"]


def test_qualify_refuses_a_billed_provider(tmp_path):
    """M6a makes no billed call: a profile or reference whose provider is not ollama is refused before any run."""
    with pytest.raises(q.QualifyRefused, match="ollama"):
        q.qualify("claude-opus", reference=None, k=1, runs_dir=tmp_path)
    with pytest.raises(q.QualifyRefused, match="ollama"):
        q.qualify("test-frontier", reference="claude-opus", k=1, runs_dir=tmp_path)
    with pytest.raises(q.QualifyRefused, match="k"):
        q.qualify("test-frontier", reference=None, k=0, runs_dir=tmp_path)
    assert not any(tmp_path.iterdir())


def test_cli_models_qualify_prints_escaped_json(tmp_path, monkeypatch, capsys):
    from gavel.cli.main import main

    _narrow(monkeypatch, CALL_TASK)
    monkeypatch.setattr(q, "make_adapter", factory(lambda p, text: expected(text)))
    assert main(["models", "qualify", "test-frontier", "--k", "1", "--runs-dir", str(tmp_path)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["profile"] == "test-frontier" and set(doc["formats"]) == set(FORMATS)
    assert main(["models", "qualify", "claude-opus", "--runs-dir", str(tmp_path)]) == 2
    assert "refused" in capsys.readouterr().out


def test_rejected_cards_counted(tmp_path, monkeypatch):
    """R40: a card BenchApprovalPort rejects is counted per run and per format, so a low success rate can be traced to
    the port. A plain Spooler stop (its dependents run) is rolled back and its post-execution card rejected."""
    _narrow(monkeypatch, STATE_TASK)
    report = q.qualify("test-frontier", reference=None, k=1, adapter_factory=factory(lambda p, text: expected(text)),
                       runs_dir=tmp_path)
    for fmt in FORMATS:
        (row,) = [r for r in report.rows if r["tool_format"] == fmt]
        events = _events(row["run_dir"])
        logged = sum(e.kind == kinds.APPROVAL_RESOLVED and e.payload.get("action") == "reject" for e in events)
        assert row["rejected"] == logged >= 1 and report.formats[fmt]["rejected"] == row["rejected"]
        assert row["success"] is False


@pytest.mark.parametrize("exc", [
    lambda: __import__("gavel.intercept.bundle", fromlist=["x"]).BundleMissing(["tool_pin\x1b[31m"]),
    lambda: ValueError("bad \x1b[2J run"),
    lambda: RuntimeError("boom"),
])
def test_cli_models_qualify_failure_is_escaped_exit_2(tmp_path, monkeypatch, capsys, exc):
    """R40: a run that fails (BundleMissing, DuplicateVisibleTool, ValueError, anything) prints one escaped line, no
    traceback, and exits 2, as cmd_run and bench do."""
    from gavel.cli.main import main

    def boom(*a, **kw):
        raise exc()

    monkeypatch.setattr(q, "qualify", boom)
    assert main(["models", "qualify", "test-frontier", "--runs-dir", str(tmp_path)]) == 2
    out = capsys.readouterr()
    assert out.out.startswith("qualify failed: ") and "\x1b" not in out.out and "Traceback" not in out.out + out.err

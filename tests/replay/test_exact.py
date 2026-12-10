from __future__ import annotations

import asyncio
import dataclasses

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, Kind, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ModelRefused, ModelUnavailable, ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import FidelityReport, ReplayDivergence, replay_exact
from gavel.tools import TOOLS, local_registry


def record(run_dir, final=None, budgets=None, status="completed"):
    """Record a run through the default Pipeline, as `gavel run` does."""
    profile = load_profile("qwen3-8b")
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), final or make_response("three words")])
    budgets = budgets or Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = local_registry()
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state),
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=adapter,
    )
    result = asyncio.run(
        run(
            "count",
            profile=profile,
            port=pipeline,
            log=log,
            principal="user:t",
            extra_fingerprint={"profile_name": "qwen3-8b"},
            budgets=budgets,
            budget_state=state,
        )
    )
    assert result.status == status
    log.close()
    return run_dir


def test_replay_zero_calls(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")

    def boom(*a, **k):
        raise AssertionError("live call during replay")

    monkeypatch.setattr("gavel.models.factory.make_adapter", boom)
    monkeypatch.setattr("gavel.cli.run.make_adapter", boom, raising=False)
    monkeypatch.setitem(TOOLS, "word_count", (TOOLS["word_count"][0], boom))
    monkeypatch.setattr(FakeAdapter, "complete", boom)
    report = replay_exact(run_dir, tmp_path / "out")
    assert isinstance(report, FidelityReport)
    assert report.equal is True, report.first_diff
    assert report.first_diff is None
    assert report.events > 10


def test_replay_detects_render_change(tmp_path, monkeypatch):
    run_dir = record(tmp_path / "RUN1")
    from gavel.core import loop

    real = loop.render

    def changed(*a, **k):
        r = real(*a, **k)
        req = r.request.model_copy(update={"system": r.request.system + " "})
        return dataclasses.replace(r, request=req)

    monkeypatch.setattr(loop, "render", changed)
    with pytest.raises(ReplayDivergence) as ei:
        replay_exact(run_dir, tmp_path / "out")
    assert ei.value.step == 1


@pytest.mark.parametrize(
    ("final", "status"),
    [
        (ModelUnavailable("ollama down: 503"), "errored"),
        (ModelRefused("no"), "refused"),
        (KeyboardInterrupt(), "interrupted"),
    ],
)
def test_replay_run_ending_in_model_call(tmp_path, final, status):
    run_dir = record(tmp_path / "RUN1", final=final, status=status)
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal is True, report.first_diff


def test_replay_budget_wall_not_replayable(tmp_path):
    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=10**9, wall_s=0), status="budget_exhausted")
    with pytest.raises(ReplayDivergence, match="not exactly replayable"):
        replay_exact(run_dir, tmp_path / "out")


# --- final review I1 / T14: replay refuses a broken or malformed source log ----------------------


def _forge_append(run_dir):
    """Append a forged, non-canonical tool.dispatched line (the reviewer's I1 reproducer)."""
    path = run_dir / "events.jsonl"
    with open(path, "ab") as fh:
        fh.write(b'{"kind": "tool.dispatched", "payload": {"tool": "forged"}}\n')


def test_replay_refuses_forged_appended_line(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    n = len(read_events(run_dir / "events.jsonl")[0])
    _forge_append(run_dir)
    with pytest.raises(ReplayRefused, match=f"source log broken at seq {n}"):
        replay_exact(run_dir, tmp_path / "out")


def test_replay_refuses_tampered_mid_log(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    path = run_dir / "events.jsonl"
    lines = path.read_bytes().split(b"\n")
    lines[5] = lines[5].replace(b'"seq":5', b'"seq": 5')
    path.write_bytes(b"\n".join(lines))
    with pytest.raises(ReplayRefused, match="source log broken at seq 5"):
        replay_exact(run_dir, tmp_path / "out")


def test_cli_replay_refuses_broken_log(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    _forge_append(run_dir)
    assert main(["replay", "--exact", str(run_dir)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("refused: source log broken at seq ")
    assert "Traceback" not in out


def test_replay_truncated_log_replays_prefix_with_warning(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    path = run_dir / "events.jsonl"
    path.write_bytes(path.read_bytes()[:-1])  # the final line loses its newline: a crashed writer
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.warning is not None and "truncated" in report.warning
    assert main(["replay", "--exact", str(run_dir)]) == 1  # the prefix lacks run.finished: event_count
    out = capsys.readouterr().out
    assert out.startswith("warning: source log truncated")


def _fake_log(run_dir, events):
    log = EventLog.create(run_dir, run_dir.name)
    for kind, payload in events:
        log.append(kind, payload, actor="harness", on_behalf_of="user:t")
    log.close()
    return run_dir


def _fp(**config):
    return {"fingerprint": {"v": 2, "config": config, "environment": {}}}


@pytest.mark.parametrize(
    ("events", "match"),
    [
        ([("input.received", {"text": "x"})], "no run.started"),
        ([("run.started", _fp(profile_name="qwen3-8b"))], "no input.received"),
        ([("run.started", {}), ("input.received", {"text": "x"})], "fingerprint"),
        ([("run.started", _fp()), ("input.received", {"text": "x"})], "profile_name"),
        (
            [("run.started", _fp(profile_name="no-such-profile", profile_hash="x")),
             ("input.received", {"text": "x"})],
            "profile",
        ),
        (
            [("run.started", _fp(profile_name="qwen3-8b")), ("input.received", {"text": "x"})],
            "profile_hash",
        ),
        ([("run.started", _fp(profile_name="qwen3-8b")), ("input.received", {})], "text"),
        (
            [("run.started", {"fingerprint": {"profile_name": "qwen3-8b"}}), ("input.received", {"text": "x"})],
            "fingerprint v1",
        ),
    ],
)
def test_replay_malformed_run_is_refused_cleanly(tmp_path, events, match):
    from gavel.replay.exact import ReplayRefused

    run_dir = _fake_log(tmp_path / "RUNX", events)
    with pytest.raises(ReplayRefused, match=match):
        replay_exact(run_dir, tmp_path / "out")


def test_cli_replay_malformed_run_has_no_traceback(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = _fake_log(tmp_path / "RUNX", [("input.received", {"text": "x"})])
    assert main(["replay", "--exact", str(run_dir)]) == 1
    assert capsys.readouterr().out.startswith("refused: ")


def test_cli_replay_empty_log_refused(tmp_path, capsys):
    from gavel.cli.main import main

    (tmp_path / "RUNX").mkdir()
    (tmp_path / "RUNX" / "events.jsonl").write_bytes(b"")
    assert main(["replay", "--exact", str(tmp_path / "RUNX")]) == 1
    assert capsys.readouterr().out.startswith("refused: ")


def test_replay_refuses_folder_run_id_mismatch(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    moved = run_dir.rename(tmp_path / "OTHER")
    with pytest.raises(ReplayRefused, match="run_id"):
        replay_exact(moved, tmp_path / "out")


def test_cli_replay_dir_name_is_replay_run_id(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    assert main(["replay", "--exact", str(run_dir)]) == 0
    (out_dir,) = [p for p in tmp_path.iterdir() if ".replay-" in p.name]
    replayed, _ = read_events(out_dir / "events.jsonl")
    assert replayed[0].run_id == out_dir.name.split(".replay-", 1)[1]


# --- T3: replay compares config, notes environment ----------------------------------------------


def _edit_run_started(run_dir, fn):
    """Edit the recorded run.started payload and re-chain the whole log (pre-flight C2)."""
    import json

    from gavel.core.canon import canonical, sha256_hex
    from gavel.core.events import GENESIS

    path = run_dir / "events.jsonl"
    prev = GENESIS
    out = []
    for i, line in enumerate(path.read_bytes().split(b"\n")):
        if not line:
            continue
        d = json.loads(line)
        if i == 0:
            assert d["kind"] == "run.started"
            fn(d["payload"]["fingerprint"])
        d["prev_hash"] = prev
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
        prev = d["hash"]
        out.append(canonical(d))
    path.write_bytes(b"\n".join(out) + b"\n")


def test_replay_ignores_environment_but_notes_it(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")

    def patch(fp):
        fp["environment"]["python_version"] = "0.0.1"
        fp["environment"]["python_executable"] = "/elsewhere/python"

    _edit_run_started(run_dir, patch)
    assert main(["replay", "--exact", str(run_dir)]) == 0
    out = capsys.readouterr().out
    notes = [ln for ln in out.splitlines() if ln.startswith("note: environment differs: ")]
    assert len(notes) == 2
    assert any(ln.startswith("note: environment differs: python_version 0.0.1 -> ") for ln in notes)
    assert any(" python_executable /elsewhere/python -> " in ln for ln in notes)
    assert "fidelity: equal" in out


def test_replay_compares_config(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"].update(render_policy="v0"))
    assert main(["replay", "--exact", str(run_dir)]) == 1
    assert "fidelity: DIFFERENT" in capsys.readouterr().out


def test_replay_refuses_v1_fingerprint(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp.pop("v"))
    assert main(["replay", "--exact", str(run_dir)]) == 1
    assert capsys.readouterr().out.startswith("refused: recorded with fingerprint v1; re-record the run")


# --- final review I1: a non-neutral wrap decision breaks exact replay (M3b open decision 1) ----------


class _ShadowPassWrap:
    """A shadow wrap that only passes through: its recorded decision.made Allow is not reproduced in replay."""

    id = "snap"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_TOOL})
    priority = 50
    mode = "shadow"
    on_error = "deny"
    timeout_s = 5.0

    async def around(self, ctx, call_next):
        return await call_next(ctx)


@pytest.mark.xfail(strict=True, reason="M3b: replay cut level, open decision 1")
def test_shadow_wrap_run_replays_equal(tmp_path):
    profile = load_profile("qwen3-8b")
    run_dir = tmp_path / "RUN1"
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("three")])
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = local_registry()
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state), _ShadowPassWrap()],
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=adapter,
    )
    asyncio.run(run("count", profile=profile, port=pipeline, log=log, principal="user:t",
                    extra_fingerprint={"profile_name": "qwen3-8b"}, budgets=budgets, budget_state=state))
    log.close()
    report = replay_exact(run_dir, tmp_path / "replay", extra_interceptors=[_ShadowPassWrap()])
    assert report.equal, report.first_diff


# --- final review M8: the fingerprint version is checked first, and named --------------------------------


@pytest.mark.parametrize(("edit", "v"), [(lambda fp: fp.pop("v"), 1), (lambda fp: fp.update(v=3), 3)])
def test_replay_checks_fingerprint_version_before_budget_wall(tmp_path, capsys, edit, v):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=10**9, wall_s=0), status="budget_exhausted")
    _edit_run_started(run_dir, edit)
    assert main(["replay", "--exact", str(run_dir)]) == 1
    assert capsys.readouterr().out == f"refused: recorded with fingerprint v{v}; re-record the run\n"

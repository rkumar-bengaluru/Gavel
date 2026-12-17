from __future__ import annotations

import asyncio
import dataclasses

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, edit_fingerprint, make_response

from gavel.change.executor import InProcessChangeExecutor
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
    profile = load_profile("test-frontier")
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), final or make_response("three words")])
    budgets = budgets or Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = local_registry()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state, ex),
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=adapter,
        executor=ex,
    )
    result = asyncio.run(
        run(
            "count",
            profile=profile,
            port=pipeline,
            log=log,
            principal="user:t",
            extra_fingerprint={"profile_name": "test-frontier"},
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
    from gavel.core import step

    real = step.render

    def changed(*a, **k):
        r = real(*a, **k)
        req = r.request.model_copy(update={"system": r.request.system + " "})
        return dataclasses.replace(r, request=req)

    monkeypatch.setattr(step, "render", changed)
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
    assert main(["replay", "--exact", str(run_dir)]) == 2  # refused (M4a Task 12)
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
    return {"fingerprint": {"v": 2, "config": {"render_policy": "v4", **config}, "environment": {}}}


@pytest.mark.parametrize(
    ("events", "match"),
    [
        ([("input.received", {"text": "x"})], "no run.started"),
        ([("run.started", _fp(profile_name="test-frontier"))], "no input.received"),
        ([("run.started", {}), ("input.received", {"text": "x"})], "fingerprint"),
        ([("run.started", _fp()), ("input.received", {"text": "x"})], "profile_name"),
        (
            [("run.started", _fp(profile_name="no-such-profile", profile_hash="x")),
             ("input.received", {"text": "x"})],
            "profile",
        ),
        (
            [("run.started", _fp(profile_name="test-frontier")), ("input.received", {"text": "x"})],
            "profile_hash",
        ),
        ([("run.started", _fp(profile_name="test-frontier")), ("input.received", {})], "text"),
        (
            [("run.started", {"fingerprint": {"profile_name": "test-frontier"}}), ("input.received", {"text": "x"})],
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
    assert main(["replay", "--exact", str(run_dir)]) == 2  # refused (M4a Task 12)
    assert capsys.readouterr().out.startswith("refused: ")


def test_cli_replay_empty_log_refused(tmp_path, capsys):
    from gavel.cli.main import main

    (tmp_path / "RUNX").mkdir()
    (tmp_path / "RUNX" / "events.jsonl").write_bytes(b"")
    assert main(["replay", "--exact", str(tmp_path / "RUNX")]) == 2  # refused (M4a Task 12)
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


_edit_run_started = edit_fingerprint  # edit run.started's fingerprint, re-chain the log (pre-flight C2)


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
    _edit_run_started(run_dir, lambda fp: fp["config"].update(sampling={"temperature": 0.5}))
    assert main(["replay", "--exact", str(run_dir)]) == 1
    assert "fidelity: DIFFERENT" in capsys.readouterr().out


def test_pre_m4a_recording_refused(tmp_path):
    """C9: a v2 recording is pre-M4a; exact and cut-point replay both refuse it with the re-record message."""
    import shutil

    from gavel.cli.replay import cmd_replay_cut_point
    from gavel.policies import LISTS_PATH
    from gavel.replay.exact import ReplayRefused

    run = record(tmp_path / "RUN1")
    _edit_run_started(run, lambda fp: fp["config"].update(render_policy="v2"))
    with pytest.raises(ReplayRefused, match=r"render policy v2 \(before M6\); re-record the run"):
        replay_exact(run, tmp_path / "o")
    shipped_policy_dir = tmp_path / "policies"
    shipped_policy_dir.mkdir()
    shutil.copyfile(LISTS_PATH, shipped_policy_dir / "lists.yaml")
    assert cmd_replay_cut_point([str(run)], str(shipped_policy_dir)) == 2


def test_exact_replay_refuses_render_v1_recording(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"].update(render_policy="v1"))
    with pytest.raises(ReplayRefused, match=r"recorded with render policy v1 \(before M6\); re-record the run"):
        replay_exact(run_dir, tmp_path / "out")


@pytest.mark.parametrize("value", ["v0", "v2", "v3", None])
def test_exact_replay_refusal_names_any_render_policy_but_v4(tmp_path, value):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"].update(render_policy=value))
    with pytest.raises(ReplayRefused, match=f"recorded with render policy {value} "):
        replay_exact(run_dir, tmp_path / "out")


def test_replay_refuses_v1_fingerprint(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp.pop("v"))
    assert main(["replay", "--exact", str(run_dir)]) == 2  # refused (M4a Task 12)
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


def test_shadow_wrap_run_replays_equal(tmp_path):
    profile = load_profile("test-frontier")
    run_dir = tmp_path / "RUN1"
    log = EventLog.create(run_dir, "RUN1")
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("three")])
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = local_registry()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), _ShadowPassWrap()],
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=adapter,
        executor=ex,
    )
    asyncio.run(run("count", profile=profile, port=pipeline, log=log, principal="user:t",
                    extra_fingerprint={"profile_name": "test-frontier"}, budgets=budgets, budget_state=state))
    log.close()
    report = replay_exact(run_dir, tmp_path / "replay", extra_interceptors=[_ShadowPassWrap()])
    assert report.equal, report.first_diff


# --- final review M8: the fingerprint version is checked first, and named --------------------------------


@pytest.mark.parametrize(("edit", "v"), [(lambda fp: fp.pop("v"), 1), (lambda fp: fp.update(v=3), 3)])
def test_replay_checks_fingerprint_version_before_budget_wall(tmp_path, capsys, edit, v):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=10**9, wall_s=0), status="budget_exhausted")
    _edit_run_started(run_dir, edit)
    assert main(["replay", "--exact", str(run_dir)]) == 2  # refused (M4a Task 12)
    assert capsys.readouterr().out == f"refused: recorded with fingerprint v{v}; re-record the run\n"


# --- M3b Task 2b: replay cuts at the transport and the adapter (decision 1) ---------------------------


class _Wrap:
    """A tool wrap whose around() is `fn(ctx, call_next)`; counts how often it is entered."""

    kind = Kind.WRAP
    version = "1"
    priority = 50
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, fn, *, mode="enforce", hooks=frozenset({Hook.WRAP_TOOL})):
        self.id = id
        self.fn = fn
        self.mode = mode
        self.hooks = hooks
        self.entered = 0

    async def around(self, ctx, call_next):
        self.entered += 1
        return await self.fn(ctx, call_next)


def _destructive_registry(servers=(), artifacts=False):
    from gavel.tools.manifest import ToolManifest

    registry = local_registry(servers, artifacts=artifacts)
    registry.manifests[("toy", "word_count")] = ToolManifest(
        tool="word_count", server="toy", risk="destructive", model_visible=True, category="text"
    )
    return registry


def _record_with(run_dir, interceptors=(), *, approvals=(), registry=None, **pipeline_kw):
    """record() with extra interceptors, approvals and clocks: one word_count call, then a final answer."""
    profile = load_profile("test-frontier")
    log = EventLog.create(run_dir, run_dir.name)
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(profile, [make_response(tool_calls=[call]), make_response("three words")])
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = registry if registry is not None else local_registry()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *interceptors],
        log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"),
        ScriptedApprovalPort(list(approvals)),
        tools={name: fn for name, (_, fn) in TOOLS.items()},
        registry=registry,
        adapter=adapter,
        **pipeline_kw,
        executor=ex,
    )
    result = asyncio.run(run("count", profile=profile, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier"}, budgets=budgets, budget_state=state))
    log.close()
    ran = any(e.kind == "tool.dispatched" for e in log.events)
    if registry.manifest(("toy", "word_count")).risk == "read" or not ran:
        assert result.status == "completed"
    else:  # no settle spec: the entry stays open and 6.7 plans unknown (ledger_escalate): a halt (Task 13a)
        assert result.status == "halted" and log.events[-1].payload["reason"] == "escalated:word_count:unknown"
    return log


def _decisions(log, interceptor):
    return [e.payload for e in log.events if e.kind == "decision.made" and e.payload["interceptor"] == interceptor]


async def _raise_after(ctx, call_next):
    await call_next(ctx)
    raise RuntimeError("wrap broke")


def test_traceback_blob_is_logged_but_not_compared(tmp_path):
    """Final review M1: a traceback names source lines and paths, so two runs that differ only in its text
    compare equal; any other blob difference still diverges."""
    from gavel.replay.exact import compare_events

    rec = _record_with(tmp_path / "RUN1", [_Wrap("breaks", _raise_after)])
    i = next(n for n, e in enumerate(rec.events) if "traceback" in e.blobs)
    other = list(rec.events)
    other[i] = dataclasses.replace(rec.events[i], blobs={**rec.events[i].blobs, "traceback": "0" * 64})
    assert compare_events(rec.events, other).equal
    other[i] = dataclasses.replace(rec.events[i], blobs={**rec.events[i].blobs, "extra": "0" * 64})
    report = compare_events(rec.events, other)
    assert not report.equal and report.first_diff["field"] == "blobs"
    j = next(n for n, e in enumerate(rec.events) if e.blobs and "traceback" not in e.blobs)
    other = list(rec.events)
    other[j] = dataclasses.replace(rec.events[j], blobs={k: "0" * 64 for k in rec.events[j].blobs})
    assert not compare_events(rec.events, other).equal


def test_enforce_wrap_host_error_run_replays_equal(tmp_path):
    rec = _record_with(tmp_path / "RUN1", [_Wrap("breaks", _raise_after)])
    [d] = _decisions(rec, "breaks@1")
    assert d["reason"] == "host_error:RuntimeError" and d["effective"] == "Deny"
    assert any(e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call" for e in rec.events)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[_Wrap("breaks", _raise_after)])
    assert report.equal, report.first_diff


async def _shadow_model_sub(ctx, call_next):
    await call_next(ctx)
    from gavel.intercept.contract import Substitute

    return Substitute(make_response("not applied").model_dump(mode="json"), "shadow_sub")


def test_shadow_wrap_model_decision_replays_equal(tmp_path):
    def wrap():
        return _Wrap("msub", _shadow_model_sub, mode="shadow", hooks=frozenset({Hook.WRAP_MODEL}))

    rec = _record_with(tmp_path / "RUN1", [wrap()])
    assert [d["verdict"] for d in _decisions(rec, "msub@1")] == ["Substitute", "Substitute"]
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[wrap()])
    assert report.equal, report.first_diff


async def _swap_args(ctx, call_next):
    return await call_next(dataclasses.replace(ctx, tool=dataclasses.replace(ctx.tool, args={"text": "x"})))


def test_args_mismatch_refusal_replays_equal(tmp_path, monkeypatch):
    """R9 by construction: the real Dispatcher refuses the swapped args in replay exactly as it did live."""
    from gavel.mcp.recorded import RecordedTransport

    rec = _record_with(tmp_path / "RUN1", [_Wrap("swap", _swap_args)])
    assert [d["reason"] for d in _decisions(rec, "dispatch@1")] == ["args_mismatch"]
    calls = []
    real = RecordedTransport.call

    async def spy(self, *a, **k):
        calls.append(a)
        return await real(self, *a, **k)

    monkeypatch.setattr(RecordedTransport, "call", spy)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[_Wrap("swap", _swap_args)])
    assert report.equal, report.first_diff
    replayed, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert [e.payload["reason"] for e in replayed if e.kind == "decision.made"
            and e.payload["interceptor"] == "dispatch@1"] == ["args_mismatch"]
    assert calls == []


def test_approval_expired_refusal_replays_equal(tmp_path, monkeypatch):
    from gavel.approval.port import ApprovalDecision

    monkeypatch.setattr("gavel.replay.exact.local_registry", _destructive_registry)
    rec = _record_with(tmp_path / "RUN1", approvals=[ApprovalDecision("approve", "human:a")],
                       registry=_destructive_registry(), clock=lambda: 1000.0, dispatch_clock=lambda: 10.0**9)
    [d] = _decisions(rec, "dispatch@1")
    assert d["reason"] == "approval_expired" and d["token_checked_at"] == 10.0**9
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal, report.first_diff


async def _equal_copy(ctx, call_next):
    from gavel.intercept.contract import ToolOutcome

    out = await call_next(ctx)
    return ToolOutcome(status="unknown", transport=dataclasses.replace(out.transport))


def test_substituted_equal_text_replays_equal(tmp_path):
    rec = _record_with(tmp_path / "RUN1", [_Wrap("copy", _equal_copy)])
    [r] = [e for e in rec.events if e.kind == "tool.result" and e.payload.get("purpose") == "model_call"]
    assert r.payload["origin"] == "substituted" and "transport" not in r.payload
    [prop] = [e for e in rec.events if e.kind == "tool.proposed"]
    assert r.parent_seq == prop.seq  # rule 3: served by call_id, not by parent_seq
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[_Wrap("copy", _equal_copy)])
    assert report.equal, report.first_diff


async def _passthrough(ctx, call_next):
    return await call_next(ctx)


def test_replay_runs_dispatcher_and_wraps(tmp_path):
    live = _Wrap("count", _passthrough)
    rec = _record_with(tmp_path / "RUN1", [live])
    assert live.entered == 1
    replayed = _Wrap("count", _passthrough)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[replayed])
    assert report.equal, report.first_diff
    assert replayed.entered == 1
    events, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert [e.payload["ticket_id"] for e in events if e.kind == "tool.dispatched"] == [
        e.payload["ticket_id"] for e in rec.events if e.kind == "tool.dispatched"
    ]


def test_replay_serves_local_tool_from_recording(tmp_path, monkeypatch):
    from gavel.mcp.dispatch import LocalToolTransport

    run_dir = record(tmp_path / "RUN1")

    async def boom(self, *a, **k):
        raise AssertionError("the local transport was reached during replay")

    monkeypatch.setattr(LocalToolTransport, "call", boom)  # a raise here would be an error result: unequal
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal, report.first_diff


def _rechain(run_dir, edit):
    """Edit every recorded event dict in place and re-hash the chain, so the log is not refused as broken."""
    import json

    from gavel.core.canon import canonical, sha256_hex
    from gavel.core.events import GENESIS

    path = run_dir / "events.jsonl"
    prev = GENESIS
    out = []
    for line in path.read_bytes().split(b"\n"):
        if not line:
            continue
        d = json.loads(line)
        edit(d)
        d["prev_hash"] = prev
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
        prev = d["hash"]
        out.append(canonical(d))
    path.write_bytes(b"\n".join(out) + b"\n")


def test_replay_refuses_pre_m3b_recording(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")

    def strip(d):
        if d["kind"] == "tool.dispatched" and d["payload"].get("purpose") == "model_call":
            d["payload"].pop("call_id")

    _rechain(run_dir, strip)
    with pytest.raises(ReplayRefused, match=r"recorded before M3b \(tool.dispatched has no call_id\); re-record"):
        replay_exact(run_dir, tmp_path / "out")


def _approved_run(run_dir, monkeypatch):
    """A destructive word_count, approved and dispatched: one minted token, one token_checked_at."""
    from gavel.approval.port import ApprovalDecision

    monkeypatch.setattr("gavel.replay.exact.local_registry", _destructive_registry)
    return _record_with(run_dir, approvals=[ApprovalDecision("approve", "human:a")],
                        registry=_destructive_registry(), clock=lambda: 1000.1, dispatch_clock=lambda: 1100.0)


def test_token_clock_exhaustion_surfaces_as_its_divergence(tmp_path, monkeypatch):
    _approved_run(tmp_path / "RUN1", monkeypatch)

    def strip(d):
        if d["kind"] == "tool.dispatched":
            d["payload"].pop("token_checked_at", None)

    _rechain(tmp_path / "RUN1", strip)
    with pytest.raises(ReplayDivergence) as div:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert div.value.expected == "a recorded token check clock reading (#1)"
    assert div.value.got == "no more recorded readings"


def test_replay_mints_the_recorded_expiry(tmp_path, monkeypatch):
    rec = _approved_run(tmp_path / "RUN1", monkeypatch)
    replay_exact(tmp_path / "RUN1", tmp_path / "out")
    replayed, _ = read_events(tmp_path / "out" / "events.jsonl")

    def expiry(events):
        # A post-execution card's approval.resolved carries no token (Task 14): it reads no clock.
        return [e.payload["token"]["expires_at"] for e in events if e.kind == "approval.resolved"
                and "token" in e.payload]

    assert expiry(replayed) == expiry(rec.events) == [1000.1 + 300]


def _set_token_expiry(d):
    if d["kind"] == "approval.resolved" and "token" in d["payload"]:
        d["payload"]["token"]["expires_at"] = "soon"


def _set_checked_at(d):
    if d["kind"] == "tool.dispatched" and "token_checked_at" in d["payload"]:
        d["payload"]["token_checked_at"] = None


def _drop_request_hash(d):
    if d["kind"] == "context.rendered":
        d["payload"].pop("request_hash")


def _drop_response_blob(d):
    if d["kind"] == "model.response":
        d["blobs"].pop("response")


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (_set_token_expiry, "a recorded token mint clock reading (#1)"),
        (_set_checked_at, "a recorded token check clock reading (#1)"),
        (_drop_request_hash, "a recorded request_hash"),
        (_drop_response_blob, "a well-formed recorded response"),
    ],
)
def test_malformed_recording_is_a_clean_divergence(tmp_path, monkeypatch, edit, expected):
    _approved_run(tmp_path / "RUN1", monkeypatch)
    _rechain(tmp_path / "RUN1", edit)
    with pytest.raises(ReplayDivergence) as div:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert div.value.expected == expected


def test_replay_refuses_recording_without_executor(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"]["port"].pop("executor"))
    with pytest.raises(ReplayRefused, match=r"config\.port\.executor.*re-record the run"):
        replay_exact(run_dir, tmp_path / "out")


def test_replay_malformed_executor_refused(tmp_path):
    """M4a Task 12 fix round 1: prepare refuses a malformed executor row before anything runs (it was a
    ReplayDivergence raised while building the executor, so exact replay exited 1, not 2)."""
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"]["port"].__setitem__("executor", {"id": 3}))
    with pytest.raises(ReplayRefused, match=r"^malformed run: config\.port\.executor "):
        replay_exact(run_dir, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --- M3c Task 8: post-execution decision hook, no-port replay, no harness-origin fallback --------------------


def _risk_registry(risk):
    def build(servers=(), artifacts=False):
        from gavel.tools.manifest import ToolManifest

        registry = local_registry(servers, artifacts=artifacts)
        registry.manifests[("toy", "word_count")] = ToolManifest(
            tool="word_count", server="toy", risk=risk, model_visible=True, category="text"
        )
        return registry

    return build


def _record_calls(run_dir, monkeypatch, risk, calls, port):
    """Record one batch of word_count calls under a `risk` manifest (no settle spec, no reversibility), then a
    final answer; replay builds the same registry."""
    build = _risk_registry(risk)
    monkeypatch.setattr("gavel.replay.exact.local_registry", build)
    profile = load_profile("test-frontier")
    log = EventLog.create(run_dir, run_dir.name)
    reqs = [ToolCallReq(id=f"c{i}", name="word_count", args={"text": t}, raw_args=None, parse_error=None)
            for i, t in enumerate(calls)]
    adapter = FakeAdapter(profile, [make_response(tool_calls=reqs), make_response("done")])
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()
    registry = build()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        required_interceptors(registry, budgets, state, ex), log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"), port,
        tools={name: fn for name, (_, fn) in TOOLS.items()}, registry=registry, adapter=adapter, executor=ex,
    )
    result = asyncio.run(run("count", profile=profile, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier"}, budgets=budgets, budget_state=state))
    log.close()
    return result, log


def test_post_exec_no_port_decision_hook(tmp_path, monkeypatch):
    """An irreversible write passes pre-execution with no card, runs, and its unknown outcome escalates
    (ledger_escalate): with no port the run halts, and the decision is logged under post_tool_call."""
    result, log = _record_calls(tmp_path / "RUN1", monkeypatch, "write", ["a b c"], None)
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "escalated:word_count:unknown:no_port"
    [d] = _decisions(log, "no_approval_port@1")
    assert d["hook"] == "post_tool_call" and d["reason"] == "no_approval_port" and d["call_id"] == "c0"
    assert any(e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call" for e in log.events)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal, report.first_diff


def test_pre_exec_no_port_run_replays_equal(tmp_path, monkeypatch):
    """Plan C10: a destructive call with no port is denied before it runs, the Deny is logged, and the run
    replays with no port (a replay port would ask, and reject)."""
    result, log = _record_calls(tmp_path / "RUN1", monkeypatch, "destructive", ["a b c"], None)
    assert result.status == "completed"
    [d] = _decisions(log, "no_approval_port@1")
    assert d["hook"] == "pre_tool_call" and d["reason"] == "no_approval_port" and d["tool"] == "word_count"
    assert not any(e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call" for e in log.events)
    assert not any(e.kind == "approval.requested" for e in log.events)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal, report.first_diff


def test_budget_exhausted_post_exec_halt_replays_equal(tmp_path, monkeypatch):
    """Three destructive calls in one batch: three pre-execution cards and two post-execution ones use the five
    escalations; the third post-execution card finds none left and halts, logged under post_tool_call."""
    from gavel.approval.port import ApprovalDecision

    port = ScriptedApprovalPort([ApprovalDecision("approve", "human:a")] * 5)
    result, log = _record_calls(tmp_path / "RUN1", monkeypatch, "destructive", ["a", "b", "c"], port)
    assert result.status == "halted"
    assert log.events[-1].payload["reason"] == "escalated:word_count:unknown:budget_exhausted"
    [d] = _decisions(log, "escalation_budget@1")
    assert d["hook"] == "post_tool_call" and d["call_id"] == "c2"
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal, report.first_diff


def test_harness_origin_without_transport_record_diverges(tmp_path, monkeypatch):
    """The send began and the transport answer was lost (the inner layer raised after the send): the model's
    result is harness-made with no transport outcome. Replay cannot serve that seq: a divergence naming it."""
    from gavel.mcp.dispatch import Dispatcher

    real = Dispatcher._send

    async def lost(self, *a, **k):
        await real(self, *a, **k)
        raise RuntimeError("connection lost after the send")

    with monkeypatch.context() as m:
        m.setattr(Dispatcher, "_send", lost)
        _, log = _record_calls(tmp_path / "RUN1", monkeypatch, "write", ["a b c"], None)
    [r] = [e for e in log.events if e.kind == "tool.result" and e.payload.get("purpose") == "model_call"]
    assert r.payload["origin"] == "harness" and r.payload.get("transport_outcome") is None
    assert "transport" not in r.payload
    seq = r.parent_seq
    assert log.events[seq].kind == "tool.dispatched"
    with pytest.raises(ReplayDivergence) as exc:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert f"seq {seq}" in str(exc.value.expected)


def test_cli_exact_notes_served_gate_timeouts(tmp_path, capsys, monkeypatch):
    from gavel.cli.run import cmd_replay_exact
    from gavel.replay.exact import FidelityReport

    monkeypatch.setattr("gavel.replay.exact.replay_exact",
                        lambda *a, **k: FidelityReport(True, None, 5, served_timeouts=2))
    assert cmd_replay_exact(str(tmp_path / "RUN1")) == 0
    assert capsys.readouterr().out.splitlines() == [
        "note: 2 recorded gate timeouts served, not re-evaluated", "fidelity: equal (5 events)"]
    monkeypatch.setattr("gavel.replay.exact.replay_exact", lambda *a, **k: FidelityReport(True, None, 5))
    assert cmd_replay_exact(str(tmp_path / "RUN1")) == 0
    assert capsys.readouterr().out == "fidelity: equal (5 events)\n"


def test_render_policy_refusal_beats_budget_wall(tmp_path, capsys):
    from gavel.cli.main import main

    run_dir = record(tmp_path / "RUN1", budgets=Budgets(tokens=10**9, wall_s=0), status="budget_exhausted")
    _edit_run_started(run_dir, lambda fp: fp["config"].update(render_policy="v1"))
    assert main(["replay", "--exact", str(run_dir)]) == 2  # refused (M4a Task 12)
    assert capsys.readouterr().out == "refused: recorded with render policy v1 (before M6); re-record the run\n"


# --- M4a Task 11: spill to handle (C10) ---------------------------------------------------------------------


def _big_scenario(path):
    rows = [f"  - name: Svc{i:03d}\n    display_name: Service number {i}\n    status: Running\n"
            f"    start_mode: Manual\n    start_latency: 1\n    stop_latency: 1\n" for i in range(300)]
    path.write_text("services:\n" + "".join(rows), encoding="utf-8")
    return path


def _record_spill(root, artifacts=True):
    from gavel.bench.winsim.clock import ManualClock
    from gavel.bench.winsim.server import build_server
    from gavel.bench.winsim.state import load_scenario
    from gavel.tools.servers import winsim_spec

    scenario_path = _big_scenario(root / "big.yaml")
    clock = ManualClock()
    spec = dataclasses.replace(winsim_spec(scenario_path, 7, time_scale=0.0),
                               inproc=build_server(load_scenario(scenario_path, clock=clock, seed=7)))
    profile = load_profile("test-frontier")
    script = [
        make_response(tool_calls=[ToolCallReq(id="call_0", name="services_list", args={})]),
        make_response(tool_calls=[ToolCallReq(id="call_0", name="read_artifact", args={"handle": "art:step-1:call_0"}),
                                  ToolCallReq(id="call_1", name="grep_artifact",
                                              args={"handle": "art:step-1:call_0", "text": "svc299"})]),
        make_response("300 services"),
    ]
    adapter = FakeAdapter(profile, script)
    registry = local_registry([spec], artifacts=artifacts)
    registry.set_definitions("toy", [], impl="local")
    log = EventLog.create(root / "RUN1", "RUN1")
    state = BudgetState()
    ex = InProcessChangeExecutor(registry, clock=clock)
    pipeline = Pipeline(
        required_interceptors(registry, Budgets(tokens=profile.token_budget), state, ex), log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
        run_mode="bench", registry=registry, servers=[spec], adapter=adapter, executor=ex, artifacts=artifacts,
    )
    result = asyncio.run(run("list", profile=profile, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier", "toy": False}, budget_state=state))
    log.close()
    assert result.status == "completed", log.events[-1].payload
    return root / "RUN1", log, adapter


def test_spilled_run_replays_equal(tmp_path):
    run_dir, log, adapter = _record_spill(tmp_path)
    started = next(e for e in log.events if e.kind == "run.started")
    assert started.payload["fingerprint"]["config"]["port"]["artifacts"] is True
    results = {(e.step_id, e.payload["call_id"]): e for e in log.events
               if e.kind == "tool.result" and e.payload.get("purpose") == "model_call"}
    raw = results[("step-1", "call_0")].payload["text"]
    assert len(raw) > 8000  # the log keeps the raw text
    read = results[("step-2", "call_0")]
    assert read.actor == "server:gavel" and not read.payload["is_error"]
    assert read.payload["text"].startswith("lines 1-50 of ")
    grep = results[("step-2", "call_1")].payload["text"]
    assert grep.startswith("1 matching lines (1 shown):\n") and '"Svc299"' in grep
    # What the model saw on step 2: the services_list preview of 20 view lines, then the spill line.
    shown = next(m.text for m in adapter.requests[1].messages if m.role == "tool").splitlines()
    assert len(shown) == 21 and shown[0] == "[" and shown[-1].startswith("[Gavel: output is ")
    assert "Handle: art:step-1:call_0." in shown[-1]
    last = [m.text for m in adapter.requests[2].messages if m.role == "tool"]
    assert last[1:] == [read.payload["text"], grep]  # an artifact tool's own result is never spilled
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal, report.first_diff


def test_replay_refuses_recording_without_artifacts_port_field(tmp_path):
    from gavel.replay.exact import ReplayRefused

    run_dir = record(tmp_path / "RUN1")
    _edit_run_started(run_dir, lambda fp: fp["config"]["port"].pop("artifacts"))
    with pytest.raises(ReplayRefused, match=r"config\.port\.artifacts"):
        replay_exact(run_dir, tmp_path / "out")


def test_replay_builds_artifact_tools_only_when_recorded(tmp_path):
    run_dir = record(tmp_path / "RUN1")
    started = read_events(run_dir / "events.jsonl")[0][0]
    assert started.payload["fingerprint"]["config"]["port"]["artifacts"] is False
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal, report.first_diff
    events, _ = read_events(tmp_path / "out" / "events.jsonl")
    assert not any(e.kind == "tools.listed" and e.payload["server"] == "gavel" for e in events)


def test_bench_run_with_shadowed_policy_gate_replays_equal(tmp_path, monkeypatch):
    """Final review I5 (D26 amended): a bench run with PolicyGate in shadow binds only the enforcing ids, so a tool
    whose declared field policy_gate enforces is hidden; its replay keeps the recorded modes and binds the same ids,
    so the startup tools.listed (and the whole stream) replays equal."""
    from gavel.bench.winsim.clock import ManualClock
    from gavel.bench.winsim.server import build_server
    from gavel.bench.winsim.state import load_scenario
    from gavel.core import kinds
    from gavel.tools import manifest as manifest_module
    from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec

    real = manifest_module.ToolManifest.declared

    def declared(self):  # services_get stands for a visible tool with a policy_gate field (only hidden ones have one)
        out = real(self)
        return sorted([*out, ("args_policy.name.max", "policy_gate")]) if self.tool == "services_get" else out

    monkeypatch.setattr(manifest_module.ToolManifest, "declared", declared)
    clock = ManualClock()
    spec = dataclasses.replace(winsim_spec(WINSIM_SCENARIO, 7, time_scale=0.0),
                               inproc=build_server(load_scenario(WINSIM_SCENARIO, clock=clock, seed=7)))
    profile = load_profile("test-frontier")
    adapter = FakeAdapter(profile, [make_response(tool_calls=[ToolCallReq(id="call_0", name="services_list", args={})]),
                                    make_response("listed")])
    registry = local_registry([spec])
    registry.set_definitions("toy", [], impl="local")
    log = EventLog.create(tmp_path / "RUN1", "RUN1")
    state = BudgetState()
    ex = InProcessChangeExecutor(registry, clock=clock)
    interceptors = required_interceptors(registry, Budgets(tokens=profile.token_budget), state, ex)
    (gate,) = [i for i in interceptors if i.id == "policy_gate"]
    gate.mode = "shadow"
    pipeline = Pipeline(interceptors, log, Principal(user="user:t", host="h", elevation="standard", session_id="s"),
                        ScriptedApprovalPort([]), run_mode="bench", registry=registry, servers=[spec], adapter=adapter,
                        executor=ex)
    result = asyncio.run(run("list", profile=profile, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier", "toy": False}, budget_state=state))
    log.close()
    assert result.status == "completed", log.events[-1].payload
    assert "policy_gate" not in registry.enforced and "services_get" not in registry.visible()
    assert "services_list" in registry.visible()
    assert any(e.kind == kinds.TOOLS_LISTED for e in log.events)
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert report.equal, report.first_diff

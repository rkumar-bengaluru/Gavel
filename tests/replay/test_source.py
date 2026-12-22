"""Replay source hardening (M3c Task 7): bytes after the seal, interceptors from the fingerprint, recorded gate
timeouts served as replay boundaries (plan C9)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from conftest import FakeAdapter, ScriptedApprovalPort, make_response, rechain
from scenario.harness import fake_model, human, run_scenario

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import ReplayChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog, read_events
from gavel.core.loop import run
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Allow, Hook, Kind, Principal, ReplayDivergence, Transform
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.policies import shipped_lists
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import replay_exact
from gavel.replay.source import ReplayRefused, prepare, run_replay
from gavel.tools import MANIFEST_ROOT, TOOLS, local_registry
from gavel.tools.policy import load_policy_bundle

PROFILE = load_profile("test-frontier")


def _policy(tmp_path: Path):
    root = tmp_path / "policy"
    root.mkdir()
    lists = {k: list(v) for k, v in shipped_lists().lists.items()}
    (root / "lists.yaml").write_text(yaml.safe_dump(lists), encoding="utf-8")
    return load_policy_bundle(root)


_rechain = rechain  # edit the recorded event dicts (edit returns the new list), re-hash the chain


class _Gate:
    """A pre_tool_call gate that counts its evaluations, sleeps on some and transforms on others."""

    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    on_error = "deny"
    mode = "enforce"

    def __init__(self, id, *, priority=50, timeout_s=0.05, sleep_on=(), transform_on=(), kind=Kind.GATE):
        self.id, self.priority, self.timeout_s, self.kind = id, priority, timeout_s, kind
        self.sleep_on, self.transform_on = set(sleep_on), set(transform_on)
        self.calls = 0

    async def evaluate(self, ctx):
        n = self.calls
        self.calls += 1
        if n in self.sleep_on:
            await asyncio.sleep(0.2)
        if n in self.transform_on:
            return Transform([{"op": "replace", "path": "/text", "value": "a b"}], "shorter")
        return Allow()


def _record(run_dir: Path, interceptors=()) -> list:
    """One word_count call, then a final answer, through the default pipeline plus `interceptors`."""
    log = EventLog.create(run_dir, run_dir.name)
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(PROFILE, [make_response(tool_calls=[call]), make_response("three words")])
    budgets = Budgets(tokens=PROFILE.token_budget)
    state = BudgetState()
    registry = local_registry()
    ex = InProcessChangeExecutor(registry)
    pipeline = Pipeline(
        [*required_interceptors(registry, budgets, state, ex), *interceptors], log,
        Principal(user="user:t", host="h", elevation="standard", session_id="s"), ScriptedApprovalPort([]),
        tools={name: fn for name, (_, fn) in TOOLS.items()}, registry=registry, adapter=adapter, executor=ex,
    )
    result = asyncio.run(run("count", profile=PROFILE, port=pipeline, log=log, principal="user:t",
                             extra_fingerprint={"profile_name": "test-frontier"}, budgets=budgets, budget_state=state))
    log.close()
    assert result.status == "completed"
    return list(log.events)


def _timeouts(events, interceptor):
    return [e for e in events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == interceptor
            and e.payload["reason"] == "host_error:timeout"]


# --- bytes after the seal ---------------------------------------------------------------------------------------


def _append_valid_event(run_dir: Path) -> None:
    def edit(dicts):
        extra = dict(dicts[-2], seq=len(dicts))
        return [*dicts, extra]

    _rechain(run_dir, edit)


@pytest.mark.parametrize("tail", [b"x", b'{"kind": "tool.dispatched"', b"\r", "valid_event"])
@pytest.mark.parametrize("mode", ["exact", "cut_point"])
def test_bytes_after_seal_refused(tmp_path, tail, mode):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    path = run_dir / "events.jsonl"
    assert read_events(path)[0][-1].kind == kinds.RUN_FINISHED
    if tail == "valid_event":
        _append_valid_event(run_dir)  # a chained, newline-terminated line after run.finished
    else:
        path.write_bytes(path.read_bytes() + tail)
    with pytest.raises(ReplayRefused, match=r"^bytes after run\.finished: "):
        if mode == "exact":
            replay_exact(run_dir, tmp_path / "out")
        else:
            replay_cut_point(run_dir, tmp_path / "out", _policy(tmp_path))
    assert not (tmp_path / "out").exists()


def test_truncated_unsealed_log_still_replays_its_prefix(tmp_path):
    """A crashed writer (the run.finished line lost its newline) is not sealed: its prefix replays with a warning."""
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    path = run_dir / "events.jsonl"
    path.write_bytes(path.read_bytes()[:-1])
    assert prepare(run_dir).warning.startswith("source log truncated")


# --- interceptors from the fingerprint ---------------------------------------------------------------------------


def test_shadow_required_member_replays_with_recorded_mode(tmp_path):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human(),
                           modes={"settle_verify": "shadow"})
    events = read_events(run_dir / "events.jsonl")[0]
    rows = events[0].payload["fingerprint"]["config"]["port"]["interceptors"]
    assert {r["id"]: r["mode"] for r in rows}["settle_verify"] == "shadow"
    report = replay_exact(run_dir, tmp_path / "out")
    assert report.equal, report.first_diff


def test_unknown_recorded_interceptor_refused_by_name(tmp_path):
    _record(tmp_path / "RUN1", [_Gate("extra_gate", timeout_s=5.0), _Gate("zz_gate", timeout_s=5.0)])
    msg = ("recorded with interceptors replay cannot build: extra_gate, zz_gate; pass them as extra_interceptors")
    with pytest.raises(ReplayRefused) as info:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert str(info.value) == msg
    assert not (tmp_path / "out").exists()
    with pytest.raises(ReplayRefused, match="cannot build: zz_gate;"):
        replay_exact(tmp_path / "RUN1", tmp_path / "out2", extra_interceptors=[_Gate("extra_gate", timeout_s=5.0)])
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out3",
                          extra_interceptors=[_Gate("extra_gate", timeout_s=5.0), _Gate("zz_gate", timeout_s=5.0)])
    assert report.equal, report.first_diff


def test_required_member_version_differs_refused(tmp_path):
    _record(tmp_path / "RUN1")

    def edit(dicts):
        for row in dicts[0]["payload"]["fingerprint"]["config"]["port"]["interceptors"]:
            if row["id"] == "arg_validate":
                row["version"] = "0"
        return dicts

    _rechain(tmp_path / "RUN1", edit)
    with pytest.raises(ReplayRefused, match=r"^recorded with arg_validate@0; replay builds arg_validate@2$"):
        replay_exact(tmp_path / "RUN1", tmp_path / "out")


def test_malformed_recorded_mode_refused(tmp_path):
    _record(tmp_path / "RUN1")

    def edit(dicts):
        for row in dicts[0]["payload"]["fingerprint"]["config"]["port"]["interceptors"]:
            if row["id"] == "budget":
                row["mode"] = "loud"
        return dicts

    _rechain(tmp_path / "RUN1", edit)
    with pytest.raises(ReplayRefused, match="malformed run: recorded interceptor budget has mode 'loud'"):
        replay_exact(tmp_path / "RUN1", tmp_path / "out")


def _edit_rows(run_dir: Path, fn) -> None:
    def edit(dicts):
        port = dicts[0]["payload"]["fingerprint"]["config"]["port"]
        port["interceptors"] = fn(port["interceptors"])
        return dicts

    _rechain(run_dir, edit)


def test_required_member_recorded_off_refused(tmp_path):
    _record(tmp_path / "RUN1")
    _edit_rows(tmp_path / "RUN1", lambda rows: [dict(r, mode="off") if r["id"] == "ledger" else r for r in rows])
    with pytest.raises(ReplayRefused) as info:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert str(info.value) == "malformed run: required interceptor ledger recorded off"
    assert not (tmp_path / "out").exists()


def test_cli_required_member_recorded_off_has_no_traceback(tmp_path, capsys):
    from gavel.cli.main import main

    _record(tmp_path / "RUN1")
    _edit_rows(tmp_path / "RUN1", lambda rows: [dict(r, mode="off") if r["id"] == "ledger" else r for r in rows])
    assert main(["replay", "--exact", str(tmp_path / "RUN1")]) == 2  # refused (M4a Task 12)
    out = capsys.readouterr().out
    assert out == "refused: malformed run: required interceptor ledger recorded off\n"


def test_recorded_rows_missing_required_member_refused(tmp_path):
    _record(tmp_path / "RUN1")
    _edit_rows(tmp_path / "RUN1", lambda rows: [r for r in rows if r["id"] != "snapshot"])
    with pytest.raises(ReplayRefused) as info:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert str(info.value) == "malformed run: recorded rows lack required interceptor snapshot"
    assert not (tmp_path / "out").exists()


def test_duplicate_recorded_interceptor_refused(tmp_path):
    _record(tmp_path / "RUN1")
    _edit_rows(tmp_path / "RUN1", lambda rows: [*rows, next(r for r in rows if r["id"] == "budget")])
    with pytest.raises(ReplayRefused) as info:
        replay_exact(tmp_path / "RUN1", tmp_path / "out")
    assert str(info.value) == "malformed run: duplicate recorded interceptor budget"
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(("edit", "message"), [
    (lambda rows: [r for r in rows if r["id"] != "wam_config"], "recorded rows lack required interceptor wam_config"),
    (lambda rows: [dict(r, mode="off") if r["id"] == "wam_config" else r for r in rows],
     "required interceptor wam_config recorded off"),
    (lambda rows: [dict(r, mode="shadow") if r["id"] == "wam_config" else r for r in rows],
     "required interceptor wam_config recorded shadow"),
])
def test_wam_config_not_enforced_with_wam_server_refused(tmp_path, edit, message):
    """With windows-admin-mcp configured, check_bundle needs wam_config in enforce: refused before out_dir."""
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    _edit_rows(run_dir, edit)
    with pytest.raises(ReplayRefused) as info:
        replay_exact(run_dir, tmp_path / "out")
    assert str(info.value) == f"malformed run: {message}"
    assert not (tmp_path / "out").exists()


# --- recorded gate timeouts (C9) -----------------------------------------------------------------------------------


def test_recorded_gate_timeout_is_a_boundary(tmp_path):
    from gavel.replay.source import recorded_timeouts

    rec = _record(tmp_path / "RUN1", [_Gate("slow", sleep_on={0})])
    [t] = _timeouts(rec, "slow@1")
    assert recorded_timeouts(rec) == {("pre_tool_call", t.step_id, "c1", "slow@1"): frozenset({0})}
    replayed_gate = _Gate("slow")
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[replayed_gate])
    assert report.equal, report.first_diff
    assert replayed_gate.calls == 0
    src = prepare(tmp_path / "RUN1")
    registry = local_registry(src.servers)
    out = run_replay(src, tmp_path / "out2", registry, run_id="R2", extra_interceptors=[_Gate("slow")],
                     executor_factory=ReplayChangeExecutor)
    assert out.divergence is None and out.served_timeouts == 1


def test_recorded_gate_timeout_on_second_evaluation_only(tmp_path):
    def gates(slow_sleep_on):
        return [_Gate("slow", priority=10, sleep_on=slow_sleep_on),
                _Gate("shorten", priority=20, timeout_s=5.0, transform_on={0}, kind=Kind.TRANSFORM)]

    rec = _record(tmp_path / "RUN1", gates({1}))
    slow = [e.payload["reason"] for e in rec if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "slow@1"]
    assert slow == ["", "host_error:timeout"]  # the re-chained call's second evaluation timed out
    assert any(e.kind == kinds.ARGS_TRANSFORMED for e in rec)
    replayed = gates(())
    report = replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=replayed)
    assert report.equal, report.first_diff
    assert replayed[0].calls == 1  # the first evaluation was awaited, the second served from the recording
    assert replayed[1].calls == 1


def test_timeout_only_in_replay_stays_a_difference(tmp_path):
    """C9: a gate that times out only in replay is a fidelity difference, never hidden."""
    _record(tmp_path / "RUN1", [_Gate("slow")])
    with pytest.raises(ReplayDivergence, match="replay diverged"):  # the Deny changes what the model is sent
        replay_exact(tmp_path / "RUN1", tmp_path / "out", extra_interceptors=[_Gate("slow", sleep_on={0})])


def test_cut_point_counts_served_timeouts(tmp_path, monkeypatch):
    real = ArgValidate.evaluate
    seen = []

    async def slow_first(self, ctx):
        seen.append(1)
        if len(seen) == 1:
            await asyncio.sleep(0.2)
        return await real(self, ctx)

    with monkeypatch.context() as m:
        m.setattr(ArgValidate, "timeout_s", 0.05)
        m.setattr(ArgValidate, "evaluate", slow_first)
        run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    assert len(_timeouts(read_events(run_dir / "events.jsonl")[0], "arg_validate@2")) == 1
    report = replay_cut_point(run_dir, tmp_path / "cp", _policy(tmp_path))
    assert report.divergence is None, report.divergence
    assert report.served_timeouts == 1


# --- M4a Task 3: the executor picks the same probe server in replay ------------------------------------------------


def _probe_ports(calls: list):
    from gavel.change.types import ExecutorPorts
    from gavel.intercept.contract import TransportResult

    async def read(key, args):
        calls.append(key)
        return TransportResult(json.dumps({"name": args["name"], "status": "Running"}), False, {})

    async def unused(*a, **kw):
        raise AssertionError("not used")

    return ExecutorPorts(read=read, act=unused, append=unused, put_blob=lambda v: "", put_bytes=lambda b: "",
                         origin_run_id="R")


def test_replay_executor_picks_same_probe_server():
    from types import SimpleNamespace

    from gavel.replay.source import _servers
    from gavel.tools.servers import probes_spec

    live_servers = [probes_spec()]
    recorded_servers = _servers({"port": {"servers": [s.fingerprint() for s in live_servers]}})
    assert all(s.replayed for s in recorded_servers)
    assert [s.fingerprint() for s in recorded_servers] == [s.fingerprint() for s in live_servers]
    started = SimpleNamespace(kind=kinds.RUN_STARTED, payload={
        "fingerprint": {"config": {"port": {"executor": {"id": "inprocess", "authority": "gavel"}}}}})
    registry = local_registry(recorded_servers)
    live_calls: list = []
    replay_calls: list = []
    live_ex = InProcessChangeExecutor(registry, servers=live_servers)
    live_ex.bind(_probe_ports(live_calls))
    replay_ex = ReplayChangeExecutor(registry, [started], servers=recorded_servers)
    replay_ex.bind(_probe_ports(replay_calls))
    asyncio.run(live_ex._bound()[1].svc_state("EventLog"))
    asyncio.run(replay_ex._bound()[1].svc_state("EventLog"))
    assert live_calls == replay_calls == [("gavel-probes", "probe_svc_state")]


def test_run_replay_passes_the_recorded_servers_to_the_executor(tmp_path):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    src = prepare(run_dir)
    seen: list = []

    def factory(registry, recorded, **kw):
        seen.append(kw)
        return ReplayChangeExecutor(registry, recorded, **kw)

    registry = local_registry(src.servers, artifacts=src.artifacts)
    if not src.toy_on:
        registry.set_definitions("toy", [], impl="local")
    out = run_replay(src, tmp_path / "out", registry, run_id="R2", executor_factory=factory)
    assert out.divergence is None
    assert [k["servers"] for k in seen] == [src.servers] and src.servers and all(s.replayed for s in src.servers)
    assert seen[0]["recorded_blobs"].root == src.run_dir / "blobs"  # D19: inherited entries come from the recording


# --- M4a Task 12: the recorded approval port (config.port.approval_port) -----------------------------------------


def _portless_services_list(tmp_path: Path) -> Path:
    """A run with no approval port and no escalation: one services_list, then the answer."""
    adapter = FakeAdapter(PROFILE, [make_response(tool_calls=[ToolCallReq(id="t1", name="services_list", args={})]),
                                    make_response(text="done")])
    return run_scenario(tmp_path / "rec", "clean", adapter=adapter, approvals=None)


def test_portless_run_without_escalation_replays_portless(tmp_path):
    """No no_approval_port@1 decision was logged, yet the run had no port: replay reads config.port.approval_port
    and builds no port, so an overlay that makes the call escalate shows the Deny live would give, not Escalate."""
    run_dir = _portless_services_list(tmp_path)
    events = read_events(run_dir / "events.jsonl")[0]
    assert events[0].payload["fingerprint"]["config"]["port"]["approval_port"] is False
    assert not any(e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "no_approval_port@1" for e in events)
    assert replay_exact(run_dir, tmp_path / "out").equal
    _policy(tmp_path)  # the policy root, with the shipped lists
    raw = yaml.safe_load((MANIFEST_ROOT / "windows_admin_mcp" / "services_list.yaml").read_text(encoding="utf-8"))
    path = tmp_path / "policy" / "manifests" / "windows_admin_mcp" / "services_list.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(raw | {"risk": "destructive"}), encoding="utf-8")
    policy = load_policy_bundle(tmp_path / "policy")
    d = replay_cut_point(run_dir, tmp_path / "cp", policy).divergence
    assert d is not None and d.kind == "decision" and d.tool == "services_list"
    assert d.new.startswith("Deny (no_approval_port@1: "), d.new


@pytest.mark.parametrize("value", ["drop", "yes", None])
def test_approval_port_field_not_boolean_refused(tmp_path, value):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())
    assert read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]["config"]["port"]["approval_port"]

    def edit(dicts):
        port = dicts[0]["payload"]["fingerprint"]["config"]["port"]
        if value == "drop":
            del port["approval_port"]
        else:
            port["approval_port"] = value
        return dicts

    _rechain(run_dir, edit)
    with pytest.raises(ReplayRefused, match=r"^malformed run: config\.port\.approval_port is not a boolean$"):
        prepare(run_dir)


# --- D5: recordings made before M4b-1 ----------------------------------------------------------------------


@pytest.mark.parametrize("load", [prepare, lambda d: replay_exact(d, d.parent / "rp"),
                                  lambda d: replay_cut_point(d, d.parent / "cp", _policy(d.parent))])
def test_pre_m4b1_recording_refused(tmp_path, load):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())

    def edit(dicts):
        port = dicts[0]["payload"]["fingerprint"]["config"]["port"]
        del port["policy_rules_hash"]
        return dicts

    _rechain(run_dir, edit)
    with pytest.raises(ReplayRefused, match=r"^recorded before M4b-1 \(no PolicyGate\); re-record the run$"):
        load(run_dir)


def test_pre_m4b1_refusal_comes_before_render_policy(tmp_path):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())

    def edit(dicts):
        config = dicts[0]["payload"]["fingerprint"]["config"]
        del config["port"]["policy_rules_hash"]
        config["render_policy"] = "v2"
        return dicts

    _rechain(run_dir, edit)
    with pytest.raises(ReplayRefused, match=r"^recorded before M4b-1"):
        prepare(run_dir)


# --- M4b-1 Task 7 (D27, F8): replay of test-fake runs -----------------------------------------------------------


def _row(impl: str, name: str) -> dict:
    return {"impl": impl, "name": name, "package": "taskproc-fake", "commit": None, "launch": {}}


def test_replay_accepts_test_impl_only_with_known_server():
    from gavel.replay.source import _servers
    from gavel.tools.servers import IMPLS, PROBES_SERVER_NAME, REPLAY_IMPLS

    for name in ("windows-admin-mcp", PROBES_SERVER_NAME, "gavel-actions"):
        [spec] = _servers({"port": {"servers": [_row("test", name)]}})
        assert (spec.name, spec.impl, spec.replayed, spec.read_only) == (name, "test", True, False)
    with pytest.raises(ReplayRefused, match=r"^server 'other' is not served by impl 'test'$"):
        _servers({"port": {"servers": [_row("test", "other")]}})
    with pytest.raises(ReplayRefused, match=r"^server 'gavel-probes' is not served by impl 'winsim'$"):
        _servers({"port": {"servers": [_row("winsim", PROBES_SERVER_NAME)]}})  # IMPLS entries keep one name
    with pytest.raises(ReplayRefused, match=r"^unknown server impl 'nope'$"):
        _servers({"port": {"servers": [_row("nope", "windows-admin-mcp")]}})
    assert {k: v for k, v in REPLAY_IMPLS.items() if k != "test"} == {
        impl: frozenset({name}) for impl, (name, _) in IMPLS.items()}


def test_pin_choices_exclude_test(capsys):
    from gavel.cli.main import main
    from gavel.tools.servers import IMPLS

    assert "test" not in IMPLS
    with pytest.raises(SystemExit) as exc:
        main(["tools", "pin", "--impl", "test"])
    assert exc.value.code == 2 and "invalid choice: 'test'" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        main(["run", "--impl", "test", "hello"])
    assert exc.value.code == 2


def test_pin_choices_exclude_target(capsys):
    """`gavel tools pin --impl target` would fall through to WinSim; gavel-target's pin comes from its test helper."""
    from gavel.cli.main import main
    from gavel.tools.servers import IMPLS, REPLAY_IMPLS

    assert "target" in IMPLS and "gavel-target" in REPLAY_IMPLS["test"]
    with pytest.raises(SystemExit) as exc:
        main(["tools", "pin", "--impl", "target", "--review"])
    assert exc.value.code == 2 and "invalid choice: 'target'" in capsys.readouterr().err


# --- M4b-1 Task 8 (P9): recordings made before TargetResolve ---------------------------------------------------


def test_pre_t8_recording_refused(tmp_path):
    run_dir = run_scenario(tmp_path / "rec", "clean", adapter=fake_model(), approvals=human())

    def edit(dicts):
        port = dicts[0]["payload"]["fingerprint"]["config"]["port"]
        port["interceptors"] = [r for r in port["interceptors"] if r["id"] != "target_resolve"]
        return dicts

    _rechain(run_dir, edit)
    with pytest.raises(ReplayRefused, match=r"^recorded before M4b-1 T8 \(no TargetResolve\); re-record the run$"):
        prepare(run_dir)

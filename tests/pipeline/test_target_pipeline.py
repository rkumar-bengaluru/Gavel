"""The seven gavel-target tools through the real Pipeline (M3 A1 Task 7): reads run, writes meet today's gate.

The server is the in-process one of Task 6 over a LocalTarget in tmp_path, with impl "test", so the run is not
read-only; its pins come from the in-process listing, as the committed pin file does (tests/target/helpers.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from target.helpers import listed_definitions

from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import compare_events
from gavel.replay.source import prepare, run_replay
from gavel.target.local import LocalTarget
from gavel.target.server import TOOLS, build_server
from gavel.target.tools import ToolSession
from gavel.tools import local_registry
from gavel.tools.registry import ToolRegistry, pins_from_definitions
from gavel.tools.servers import TARGET_SERVER_NAME, ServerSpec

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
PROFILE = "test-frontier"
NO_HANG_S = 30.0


def _registry(servers: list[ServerSpec], defs) -> ToolRegistry:
    reg = local_registry(servers)
    reg.pins = {**reg.pins, **pins_from_definitions(defs)}
    reg.missing_pin_files.discard(TARGET_SERVER_NAME)
    return reg


def _spec(home: Path) -> tuple[ServerSpec, ToolSession]:
    session = ToolSession(LocalTarget(str(home), scratch=str(home), unsandboxed_for_tests=True), (str(home),))
    return ServerSpec(name=TARGET_SERVER_NAME, impl="test", executable="", argv=(), package="gavel.target",
                      commit=None, launch=(), call_timeout_s=60, inproc=build_server(session)), session


async def _run(run_dir: Path, home: Path, script: list, *, elevated: bool = False):
    """A scripted run recorded the way `gavel run` records it, so replay can read it."""
    defs = await asyncio.to_thread(listed_definitions)
    spec, session = _spec(home)
    reg = _registry([spec], defs)
    profile = load_profile(PROFILE)
    state = BudgetState()
    log = EventLog.create(run_dir, run_dir.name)
    ex = InProcessChangeExecutor(reg)
    if elevated:
        ex.set_host_facts(TARGET_SERVER_NAME, {"elevated": True})  # a stand-in for part C's host read
    approvals = ScriptedApprovalPort([])
    p = Pipeline(required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log, PRINCIPAL,
                 approvals, registry=reg, servers=[spec], adapter=FakeAdapter(profile, script), executor=ex)
    try:
        result = await asyncio.wait_for(
            run("work in the folder", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE}), NO_HANG_S)
    finally:
        log.close()
        await session.close()
    return result, log, approvals, defs


def _model(log: EventLog, kind: str) -> list:
    return [e for e in log.events if e.kind == kind and e.payload.get("purpose", "model_call") == "model_call"]


def _gate(log: EventLog, tool: str) -> dict:
    (d,) = [e.payload for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] ==
            "policy_gate@1" and e.payload["tool"] == tool]
    return d


READ_AND_PWD = make_response(tool_calls=[ToolCallReq(id="c1", name="read_file", args={"path": "a.txt"}),
                                         ToolCallReq(id="c2", name="shell", args={"command": "pwd"})])
WRITE = make_response(tool_calls=[ToolCallReq(id="c3", name="write_file", args={"path": "b.txt", "content": "x\n"})])


def test_tools_offered_only_with_the_server(tmp_path):
    spec, _ = _spec(tmp_path)
    assert {k for k in local_registry([spec]).manifests if k[0] == TARGET_SERVER_NAME} == \
        {(TARGET_SERVER_NAME, t) for t in TOOLS}
    assert not [k for k in local_registry().manifests if k[0] == TARGET_SERVER_NAME]


async def test_reads_run_writes_refused_and_replay_exact(tmp_path):
    """Unelevated (no host read, as today): read_file runs; shell and write_file, risk write, are refused
    policy:not_elevated before dispatch (ruling 3); the run replays exactly with no target reachable."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "a.txt").write_text("hello\n")
    run_dir = tmp_path / "01JREC0000000000000000000T"
    result, log, approvals, defs = await _run(run_dir, home, [READ_AND_PWD, WRITE, make_response("done")])
    assert result.status == "completed"
    events = [(e.kind, e.payload["call_id"]) for e in log.events if e.kind in (kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT)
              and e.payload.get("purpose") == "model_call"]
    assert events == [(kinds.TOOL_DISPATCHED, "c1"), (kinds.TOOL_RESULT, "c1"), (kinds.TOOL_RESULT, "c2"),
                      (kinds.TOOL_RESULT, "c3")]  # only read_file dispatched
    assert "hello" in _result(log, "c1")["text"] and not _result(log, "c1")["is_error"]
    for call_id, tool in (("c2", "shell"), ("c3", "write_file")):
        assert _gate(log, tool)["reason"] == "policy:not_elevated" and _result(log, call_id)["is_error"]
    assert not (home / "b.txt").exists() and not approvals.cards
    # exact replay: the recorded servers are rebuilt and launch nothing, so no target is reachable
    src = prepare(run_dir)
    assert [(s.name, s.impl, s.replayed, s.inproc) for s in src.servers] == [(TARGET_SERVER_NAME, "test", True, None)]
    out = await asyncio.to_thread(run_replay, src, tmp_path / "replay", _registry(src.servers, defs), run_id="R2")
    assert out.divergence is None
    report = compare_events(log.events, out.events)
    assert report.equal, report.first_diff


async def test_forced_shell_runs_then_escalates(tmp_path):
    """Forced through (elevated: true, a stand-in for part C), shell("pwd") is dispatched and returns its facts
    line; with no settle its entry is ledger_escalate, and with no answer scripted the run halts (fail closed)."""
    home = tmp_path / "home"
    home.mkdir()
    pwd = make_response(tool_calls=[ToolCallReq(id="c2", name="shell", args={"command": "pwd"})])
    result, log, approvals, _ = await _run(tmp_path / "run", home, [pwd, make_response("done")], elevated=True)
    kinds_of = [e.kind for e in log.events if e.payload.get("call_id") == "c2" and e.kind in (
        kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT)]
    assert kinds_of == [kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT]
    facts = json.loads(_result(log, "c2")["text"].splitlines()[-1])["facts"]
    assert os.path.realpath(facts["cwd_before"]) == os.path.realpath(facts["cwd_after"]) == os.path.realpath(home)
    _escalated(log, approvals, result, "shell")


async def test_forced_write_runs_then_escalates(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    result, log, approvals, _ = await _run(tmp_path / "run", home, [WRITE, make_response("done")], elevated=True)
    assert (home / "b.txt").read_text() == "x\n"
    _escalated(log, approvals, result, "write_file")


def _result(log: EventLog, call_id: str) -> dict:
    (r,) = [e.payload for e in _model(log, kinds.TOOL_RESULT) if e.payload["call_id"] == call_id]
    return r


def _escalated(log: EventLog, approvals: ScriptedApprovalPort, result, tool: str) -> None:
    (req,) = [e.payload for e in log.events if e.kind == kinds.APPROVAL_REQUESTED]
    assert (req["tool"], req["response"]) == (tool, "ledger_escalate") and len(approvals.cards) == 1
    assert result.status == "halted"


# --- M3 A2 Task 5: the sandboxed laptop spec, launched for real through _streams under the real Pipeline ----------

def _exec_env_names(pid: int) -> list[str]:
    """The names in a process's exec-time environment (sysctl KERN_PROCARGS2), read host-side."""
    import ctypes
    import struct
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    assert libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) == 0, ctypes.get_errno()
    buf = ctypes.create_string_buffer(size.value)
    assert libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0, ctypes.get_errno()
    (argc,) = struct.unpack_from("i", buf.raw)
    parts = buf.raw[4:size.value].split(b"\0")
    i = 1  # the exec path, then NUL padding, then argc arguments, then the environment up to an empty string
    while parts[i] == b"":
        i += 1
    env = []
    for p in parts[i + argc:]:
        if not p:
            break
        env.append(p.split(b"=", 1)[0].decode())
    return env


def _committed_repo(root: Path) -> Path:
    import subprocess
    root.mkdir(parents=True)
    (root / "a.txt").write_text("hello\n")
    git = ["git", "-C", str(root), "-c", "user.email=a@b", "-c", "user.name=n"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "m"]):
        subprocess.run([*git, *args], check=True, capture_output=True, env=env)
    return root


FOUR = ["HOME", "LANG", "PATH", "TMPDIR"]
LAPTOP_SCRIPT = [
    make_response(tool_calls=[ToolCallReq(id="c1", name="read_file", args={"path": "a.txt"}),
                              ToolCallReq(id="c2", name="shell", args={"command": "env"})]),
    WRITE, make_response("done")]


@pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"), reason="macOS only")
async def test_laptop_spec_through_streams(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from target.conftest import _ps, _stop_recorded, record

    from gavel.mcp import dispatch
    from gavel.target import procs
    from gavel.target.laptop import prepare_laptop_attempt
    t = Path(os.path.realpath(tmp_path))
    root = _committed_repo(t / "work" / "root")
    a = prepare_laptop_attempt(str(root), run_id="01JLAPTOPPIPE0000000000001", attempt=1, court_home=str(t / "court"))
    assert a.spec.read_only is False and a.spec.impl == "target"

    seen: dict[str, object] = {}
    real = dispatch._streams

    @asynccontextmanager
    async def watched(spec):
        async with real(spec) as streams:
            if spec is a.spec:
                [pid] = [p for p, (_, cmd) in _ps().items() if f"--root {root} " in cmd and "-m gavel.target" in cmd]
                record(pid)
                seen["pid"], seen["start"] = pid, procs.start_time(pid)
                for _ in range(100):  # the CLI re-execs itself at start with the four names: read after that
                    if sorted(seen.setdefault("env", _exec_env_names(pid))) == FOUR:
                        break
                    await asyncio.sleep(0.1)
                    seen["env"] = _exec_env_names(pid)
            yield streams

    monkeypatch.setattr(dispatch, "_streams", watched)
    defs = await asyncio.to_thread(listed_definitions)
    reg = _registry([a.spec], defs)
    profile = load_profile(PROFILE)
    state = BudgetState()
    run_dir = t / "01JLAPTOPREC000000000000T1"
    log = EventLog.create(run_dir, run_dir.name)
    ex = InProcessChangeExecutor(reg)
    approvals = ScriptedApprovalPort([])
    p = Pipeline(required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log, PRINCIPAL,
                 approvals, registry=reg, servers=[a.spec], adapter=FakeAdapter(profile, LAPTOP_SCRIPT), executor=ex)
    try:
        result = await asyncio.wait_for(
            run("work in the folder", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE}), NO_HANG_S)
    finally:
        log.close()
        await p.aclose()  # idempotent: run() already closed it
        if "pid" in seen and procs.start_time(seen["pid"]) == seen["start"]:
            for _ in range(50):
                if procs.start_time(seen["pid"]) is None:
                    break
                await asyncio.sleep(0.1)
            assert not _stop_recorded([(seen["pid"], seen["start"])]), "laptop server outlived the run"
    assert result.status == "completed"
    assert sorted(seen["env"]) == FOUR, seen["env"]
    dispatched = [e.payload["call_id"] for e in log.events if e.kind == kinds.TOOL_DISPATCHED
                  and e.payload.get("purpose") == "model_call"]
    assert dispatched == ["c1"]
    assert "hello" in _result(log, "c1")["text"] and not _result(log, "c1")["is_error"]
    for call_id, tool in (("c2", "shell"), ("c3", "write_file")):
        assert _gate(log, tool)["reason"] == "policy:not_elevated" and _result(log, call_id)["is_error"]
    assert not (root / "b.txt").exists() and not approvals.cards
    src = prepare(run_dir)
    assert [(s.name, s.impl, s.replayed) for s in src.servers] == [(TARGET_SERVER_NAME, "target", True)]
    out = await asyncio.to_thread(run_replay, src, t / "replay", _registry(src.servers, defs), run_id="R2")
    assert out.divergence is None
    report = compare_events(log.events, out.events)
    assert report.equal, report.first_diff
    assert a.finish(clean=True) == ()

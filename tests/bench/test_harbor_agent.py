"""Gavel as a Harbor agent (M3 D): Gavel's docker target on Harbor's container, ATIF export, cancel, replay.
A fake async Harbor environment over a throwaway container; no real Harbor job, no model API."""
from __future__ import annotations

import ast
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FakeAdapter, make_response
from target.conftest import _docker, start_test_container
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from gavel.study import harbor_agent as H
from gavel.core.budgets import Budgets
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact

GAVEL = Path(__file__).parents[2] / "gavel"


class FakeEnv:
    """Harbor's BaseEnvironment as the agent uses it: type(), default_user, exec(command) on one container."""

    def __init__(self, cid: str, kind: str = "docker", user=None, hostname: str | None = None, env=None):
        self.cid, self.kind, self.default_user, self.hostname = cid, kind, user, hostname
        self._persistent_env: dict = {}
        self.task_env_config = SimpleNamespace(env=env or {})

    def type(self):
        return self.kind

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if command == "hostname" and self.hostname is not None:
            return SimpleNamespace(stdout=self.hostname + "\n", return_code=0)
        r = await asyncio.to_thread(subprocess.run, ["docker", "exec", "-w", "/work", self.cid, "sh", "-c", command],
                                    capture_output=True, text=True, timeout=60)
        return SimpleNamespace(stdout=r.stdout, return_code=r.returncode)


def _agent(tmp_path, script, steps=6, adapter=None):
    profile = load_profile("test-frontier")

    class TestAgent(H.GavelAgent):
        def model_setup(self):
            return H.ModelSetup(profile, adapter or (lambda p: FakeAdapter(p, script)), {}, (),
                                Budgets(steps=steps, tokens=2_000_000))
    return TestAgent(logs_dir=tmp_path / "agent")


def _call(i, name, **args):
    return make_response(tool_calls=[ToolCallReq(id=f"h{i}", name=name, args=args)])


@pytest.fixture
def box():
    cid = start_test_container()
    _docker("exec", cid, "mkdir", "-p", "/work")
    try:
        yield cid
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)


@pytest.mark.docker
def test_run_exports_atif_and_replays_with_the_container_gone(tmp_path, box):
    script = [_call(1, "write_file", path="x.txt", content="hi\n"), _call(2, "shell", command="cat x.txt"),
              make_response("done")]
    agent, ctx = _agent(tmp_path, script), AgentContext()
    asyncio.run(agent.run("write x.txt", FakeEnv(box), ctx))
    assert _docker("exec", box, "cat", "/work/x.txt") == "hi"
    traj = Trajectory.model_validate(json.loads((tmp_path / "agent" / "trajectory.json").read_text()))
    from gavel.study.harbor_agent import PREAMBLE
    assert traj.agent.name == "gavel" and traj.steps[0].message == PREAMBLE + "write x.txt"  # the wrapper is recorded
    assert ctx.metadata["gavel_status"] == "completed" and ctx.metadata["gavel_steps"] == 3
    assert ctx.n_input_tokens == 30 and ctx.n_output_tokens == 15  # three replies of 10 in, 5 out
    log_dir = Path(ctx.metadata["gavel_log"])
    subprocess.run(["docker", "rm", "-f", box], capture_output=True)
    assert replay_exact(log_dir, tmp_path / "r").equal


@pytest.mark.docker
def test_shell_timeout_leaves_no_process(tmp_path, box):
    script = [_call(1, "shell", command="sleep 300", timeout_s=2), make_response("done")]
    agent, ctx = _agent(tmp_path, script), AgentContext()
    asyncio.run(agent.run("wait", FakeEnv(box), ctx))
    from gavel.core import kinds
    from gavel.core.events import read_events
    ev, _ = read_events(Path(ctx.metadata["gavel_log"]) / "events.jsonl")
    res = next(e for e in ev if e.kind == kinds.TOOL_RESULT)
    assert "timed_out" in res.payload["text"] or res.payload.get("transport_outcome") == "timed_out", res.payload
    procs = _docker("exec", box, "sh", "-c", 'for p in /proc/[0-9]*; do cat "$p/cmdline" 2>/dev/null; echo; done')
    assert "sleep300" not in procs.replace("\x00", "")


@pytest.mark.docker
def test_cancel_stops_the_model_calls(tmp_path, box):
    """Review C3: a thread cannot be cancelled; the stop event ends the run at the next model call."""
    started = asyncio.Event()

    class Slow(FakeAdapter):
        async def complete(self, req):
            self.requests.append(req)
            await asyncio.sleep(0.3)
            return _call(len(self.requests), "shell", command="true")
    calls = []
    agent, ctx = _agent(tmp_path, [], steps=200,
                        adapter=lambda p: calls.append(1) or Slow(p, [])), AgentContext()

    async def go():
        t = asyncio.create_task(agent.run("loop", FakeEnv(box), ctx))
        await asyncio.sleep(2.5)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(asyncio.wait_for(go(), timeout=H.STOP_GRACE_S + 30))
    log = Path(ctx.metadata["gavel_log"]) / "events.jsonl"
    assert '"run.finished"' in log.read_text()  # the log is closed


@pytest.mark.parametrize("env,match", [
    (dict(kind="modal"), "only Harbor's docker"),
    (dict(user="agent"), "agent user"),
    (dict(env={"A": "1"}), "environment variables"),
])
def test_unsupported_environments_are_refused(tmp_path, env, match):
    agent = _agent(tmp_path, [])
    with pytest.raises(RuntimeError, match=match):
        asyncio.run(agent.run("x", FakeEnv("0" * 12, **env), AgentContext()))


@pytest.mark.docker
def test_a_container_whose_hostname_is_not_its_id_is_refused(tmp_path, box):
    agent = _agent(tmp_path, [])
    with pytest.raises(RuntimeError, match="not disposable|docker inspect"):
        asyncio.run(agent.run("x", FakeEnv(box, hostname="myhost"), AgentContext()))


def test_only_the_harbor_agent_imports_harbor():
    """Core Gavel never depends on Harbor (the optional `harbor` extra)."""
    bad = []
    for f in GAVEL.rglob("*.py"):
        if f == GAVEL / "study" / "harbor_agent.py":
            continue
        for node in ast.walk(ast.parse(f.read_text())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            bad += [f"{f.relative_to(GAVEL)}: {n}" for n in names if n == "harbor" or n.startswith("harbor.")]
    assert bad == []


@pytest.mark.docker
def test_a_service_the_agent_started_is_still_running_after_the_run(tmp_path, box):
    """M3 D: under Harbor the container is the boundary, so a server the agent started stays up for the grader."""
    script = [_call(1, "shell", command="nohup sleep 4321 >/dev/null 2>&1 &"), make_response("done")]
    agent, ctx = _agent(tmp_path, script), AgentContext()
    asyncio.run(agent.run("start a service", FakeEnv(box), ctx))
    procs = _docker("exec", box, "sh", "-c", 'for p in /proc/[0-9]*; do cat "$p/cmdline" 2>/dev/null; echo; done')
    assert "sleep4321" in procs.replace("\x00", "")
    assert '"services": "keep"' in (Path(ctx.metadata["gavel_log"]) / "events.jsonl").read_text() or \
        "services" in (Path(ctx.metadata["gavel_log"]) / "events.jsonl").read_text()

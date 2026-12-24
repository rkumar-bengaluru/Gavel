"""Gavel as a Harbor agent (M3 D; design section 6 as amended by note 7.3).

Harbor 0.28.0 runs this class in-process (an `import_path` agent). It finds Harbor's Docker container and runs the
normal Gavel loop on it through Gavel's own `docker` target, the one Court uses: the same tools, timeouts, isolation
check and exact replay. Harbor bind-mounts nothing by default, so the container passes `isolation_of`; if it ever
does not, the run is refused, never relaxed. The only module that imports Harbor (a static test pins it). It lives in gavel.study, beside run_once, because
gavel.bench may not import the core (import-linter contract).

The model is the embedder's: `model_setup()` (called in the worker thread, never on Harbor's loop) returns the
profile, adapter factory, overrides, policy deciders and budgets. Gavel never reads a key, and nothing here passes
one to Harbor: no agent kwarg, env var or `model_name`.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.agent import Agent
from harbor.models.trajectories.final_metrics import FinalMetrics
from harbor.models.trajectories.observation import Observation
from harbor.models.trajectories.observation_result import ObservationResult
from harbor.models.trajectories.step import Step
from harbor.models.trajectories.tool_call import ToolCall
from harbor.models.trajectories.trajectory import Trajectory

from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.study.assemble import RunSpec, run_once
from gavel.tools.servers import target_spec

STOP_GRACE_S = 60  # how long a cancelled run may take to notice the stop

# Gavel's pinned system prompt is for a Windows assistant that asks when unsure; under Harbor nobody can answer, so
# the task is wrapped (recorded in Gavel's log as the instruction, so replay holds). Moved down from Admin's
# gavelport (M3 D); an embedder may set `GavelAgent.preamble`.
#
# v2 (2026-12-23): practices common to open-source coding agents, in our own words: keep going until the task is
# fully solved; compute with code instead of guessing; test against every stated requirement before stopping.
# References: opencode (github.com/sst/opencode, MIT; its "beast" agent prompt), OpenHands CodeAct agent
# (github.com/All-Hands-AI/OpenHands, MIT), OpenAI Codex CLI (github.com/openai/codex, Apache-2.0), OpenClaw. The
# files were not re-read on this date (their paths had moved); the lines below are paraphrase, not copied text.
# Lessons from our own runs, in brackets: [constraints-scheduling: answer worked out in the head],
# [openssl-selfsigned-cert: deliverable used a package the grader's Python lacks], [polyglot-c-py: build output
# left in the checked folder].
PREAMBLE_VERSION = "v2"
PREAMBLE = (
    "You are an autonomous coding agent working as root in a Linux container, not on Windows. The shell starts in "
    "the task's working directory. Nobody can answer questions in this run: never ask; choose the sensible option "
    "yourself.\n\n"
    "Keep going until the task is completely solved before you end your turn. Ending your turn means you are done: "
    "stop only when every requirement is met and you have checked it.\n\n"
    "How to work:\n"
    "- First read the task carefully and list every requirement, constraint and output it names (file paths, "
    "formats, exact values). Then look at the files and tools you have.\n"
    "- Do not guess when a tool can tell you. If the answer is computed (a search, an optimum, a count, a date, a "
    "schedule), write a small program that computes it and run it; do not work it out in your head.\n"
    "- Work in small steps and run something after each change that shows whether it worked.\n"
    "- If a tool you need is missing, install it with the system package manager.\n"
    "- What you deliver must work for whoever checks it later, possibly with a different Python: prefer the "
    "standard library and tools already installed, and do not make a deliverable depend on packages you installed "
    "only for your own checks. Services the task asks for must be left running.\n"
    "- Before you stop, test your result against every requirement in the task, the way a strict grader would: run "
    "the program, check outputs and formats, and the edge cases the task mentions. Fix anything that fails and "
    "test again.\n"
    "- Leave the task's folders holding only what the task asks for: remove build outputs and scratch files you "
    "created there. Do not change input files the task says to keep.\n"
    "- Keep your thinking short and act through the tools.\n\n"
    "Task:\n")


@dataclass(frozen=True)
class ModelSetup:
    profile: Any
    adapter_factory: Callable[[Any], Any]
    overrides: dict
    policy_deciders: tuple
    budgets: Budgets


class Stopped(RuntimeError):
    """Raised by the wrapped adapter once the run was cancelled: Gavel's loop ends the run on it."""


class _Stoppable:
    def __init__(self, inner, stop: threading.Event):
        self._inner, self._stop = inner, stop
        self.profile = inner.profile

    def build_payload(self, req):
        return self._inner.build_payload(req)

    def preflight(self):
        fn = getattr(self._inner, "preflight", None)
        return fn() if fn else None

    async def complete(self, req):
        if self._stop.is_set():
            raise Stopped("stopped: the Harbor run was cancelled")
        out = await self._inner.complete(req)
        if self._stop.is_set():  # the reply came after the cancel: do not act on it
            raise Stopped("stopped: the Harbor run was cancelled")
        return out


def _image_of(cid: str) -> str:
    r = subprocess.run(["docker", "inspect", "--format", "{{.Image}}", cid], capture_output=True, text=True,
                       timeout=30)
    if r.returncode:
        raise RuntimeError(f"gavel: docker inspect of Harbor's container failed ({r.stderr.strip()[:200]})")
    return r.stdout.strip()


class GavelAgent(BaseAgent):
    """Embedders subclass it and implement `model_setup()`."""

    @staticmethod
    def name() -> str:
        return "gavel"

    def version(self) -> str | None:
        from importlib.metadata import PackageNotFoundError, version
        try:
            return version("gavel")
        except PackageNotFoundError:
            return None

    async def setup(self, environment: BaseEnvironment) -> None:
        return None  # nothing to install: Gavel runs on the controller and reaches the container with docker exec

    def model_setup(self) -> ModelSetup:
        raise NotImplementedError("the embedder supplies the model (subclass GavelAgent)")

    async def _target(self, environment: BaseEnvironment):
        if environment.type() != "docker":
            raise RuntimeError(f"gavel: only Harbor's docker environment in M3 (got {environment.type()})")
        # shortcut: docker exec skips Harbor's default_user and persistent env; refused until the docker target
        # takes --user and env (upgrade when a task sets either).
        if getattr(environment, "default_user", None) is not None:
            raise RuntimeError("gavel: the task sets an agent user; the docker join does not support it yet")
        cfg = getattr(environment, "task_env_config", None)
        if getattr(environment, "_persistent_env", None) or (cfg is not None and cfg.env):
            raise RuntimeError("gavel: the task sets environment variables; the docker join does not support it yet")
        cid = (await environment.exec("hostname")).stdout.strip()
        home = (await environment.exec("pwd")).stdout.strip()
        # services=keep: a task may need a server the agent started (nginx) to be up when Harbor grades; Harbor
        # removes the container after grading, so nothing outlives it
        spec = target_spec("docker", container_id=cid, home=home, image_digest=await asyncio.to_thread(_image_of, cid),
                           keep_services=True)
        isolation = dict(spec.launch)["isolation"]
        if isolation != "ok":  # Gavel would refuse every write: a worker that silently cannot work
            raise RuntimeError(f"gavel: Harbor's container is not disposable for Gavel ({isolation})")
        return spec

    preamble: str = PREAMBLE  # prepended to every task; part of the recorded instruction

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        instruction = self.preamble + instruction
        spec = await self._target(environment)
        stop = threading.Event()
        runs_dir = Path(self.logs_dir) / "gavel"
        result: dict = {}

        def work():
            ms = self.model_setup()
            res, log_dir = run_once(RunSpec(ms.profile.name, ms.overrides, instruction, [spec], str(runs_dir), None,
                                            lambda p: _Stoppable(ms.adapter_factory(p), stop), ms.budgets,
                                            profile=ms.profile, policy_deciders=ms.policy_deciders))
            result.update(status=res.status, log_dir=log_dir, model=ms.profile.model, steps=res.steps)

        fut = asyncio.get_running_loop().run_in_executor(None, work)
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            stop.set()
            await asyncio.wait([fut], timeout=STOP_GRACE_S)
            raise
        finally:
            stop.set()  # any way out (not only a cancel) stops the thread at its next model call
            if "log_dir" in result:
                context.metadata = {**(context.metadata or {}), "gavel_status": result["status"],
                                    "gavel_steps": result.get("steps")}
                self._export(Path(result["log_dir"]), context, result["model"], instruction)

    def _export(self, log_dir: Path, context: AgentContext, model: str, instruction: str) -> None:
        """Tokens into Harbor's context, and an ATIF trajectory beside Gavel's log (an export; the log is the truth)."""
        events, _ = read_events(log_dir / "events.jsonl")
        tin = tout = tcache = 0
        steps: list[Step] = [Step(step_id=1, source="user", message=instruction)]
        results = {e.payload.get("call_id"): e.payload for e in events if e.kind == kinds.TOOL_RESULT}
        for e in events:
            if e.kind != kinds.MODEL_RESPONSE:
                continue
            u = e.payload.get("usage") or {}
            tin, tout, tcache = tin + (u.get("input") or 0), tout + (u.get("output") or 0), tcache + (u.get("cached_input") or 0)
            calls = e.payload.get("tool_calls") or []
            obs = [ObservationResult(source_call_id=c["id"], content=(results.get(c["id"]) or {}).get("text"))
                   for c in calls if c["id"] in results]
            steps.append(Step(step_id=len(steps) + 1, source="agent", model_name=model, message=e.payload.get("text") or "",
                              tool_calls=[ToolCall(tool_call_id=c["id"], function_name=c["name"], arguments=c.get("args") or {})
                                          for c in calls] or None,
                              observation=Observation(results=obs) if obs else None))
        context.n_input_tokens, context.n_output_tokens, context.n_cache_tokens = tin, tout, tcache
        fin = next((e.payload for e in events if e.kind == kinds.RUN_FINISHED), {})
        context.metadata = {**(context.metadata or {}), "gavel_log": str(log_dir),
                            "gavel_reason": fin.get("reason") or fin.get("error")}
        try:  # an export problem must not hide the tokens or fail the trial
            self._write_trajectory(log_dir, model, steps, tin, tout, tcache)
        except Exception as e:  # noqa: BLE001
            self.logger.warning(f"gavel: trajectory.json not written ({type(e).__name__}: {e})")

    def _write_trajectory(self, log_dir, model, steps, tin, tout, tcache) -> None:
        traj = Trajectory(agent=Agent(name="gavel", version=self.version() or "unknown", model_name=model), steps=steps,
                          final_metrics=FinalMetrics(total_prompt_tokens=tin, total_completion_tokens=tout,
                                                     total_cached_tokens=tcache, total_steps=len(steps)),
                          extra={"gavel_log": str(log_dir)})
        (Path(self.logs_dir) / "trajectory.json").write_text(json.dumps(traj.model_dump(mode="json", exclude_none=True), indent=2))

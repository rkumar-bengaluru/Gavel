"""DockerTarget: one `docker exec` per call into a running container; nothing of Gavel is installed there."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess

from gavel.target.base import TargetError, TargetGone
from gavel.target.remote import RemoteTarget


def _client() -> tuple[str, str]:
    """The docker binary and daemon address, fixed now: the call's env (PATH, HOME, DOCKER_*) cannot redirect them."""
    exe = shutil.which("docker")
    if exe is None:
        raise RuntimeError("docker client not found")
    host = os.environ.get("DOCKER_HOST") or subprocess.run(
        [exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        check=True, capture_output=True, text=True).stdout.strip()
    return exe, host


class DockerTarget(RemoteTarget):
    kind = "docker"

    def __init__(self, container_id: str, home: str, *, user: str | None = None):
        self.home, self._id, self._user = home, container_id, user
        exe, host = _client()
        self._docker = [exe, "-H", host]
        r = subprocess.run([*self._docker, "inspect", "--format", "{{.Image}}", container_id],
                           check=False, capture_output=True, text=True)
        if r.returncode != 0:
            raise TargetGone(f"container {container_id}: {r.stderr.strip()}")
        self.identity = {"container_id": container_id, "image_digest": r.stdout.strip()}

    async def _alive(self) -> bool:
        proc = await asyncio.create_subprocess_exec(
            *self._docker, "inspect", "--format", "{{.State.Running}}", self._id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return proc.returncode == 0 and out.strip() == b"true"

    def _gone(self) -> str:
        return f"container {self._id} is not running"

    def _cwd_failed(self, code: int, err: bytes) -> bool:
        return code == 127 and b"chdir to cwd" in err

    def _client_env(self, env: dict[str, str]) -> dict:
        return {**os.environ, **env}

    def _argv(self, argv: list[str], cwd: str, secs: int, env: dict[str, str]) -> list[str]:
        if any(name.startswith("DOCKER_") for name in env):  # would reconfigure the client (TLS, config)
            raise TargetError("bad_arg", "DOCKER_* variables cannot be passed to a docker target")
        return [*self._docker, "exec", "-i", *(["-u", self._user] if self._user else []), "-w", cwd,
                *[a for name in env for a in ("-e", name)],  # values only in the client's own environment
                self._id, "timeout", "-k", "5s", f"{secs}s", *argv]

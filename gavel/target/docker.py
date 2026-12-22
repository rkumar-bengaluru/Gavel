"""DockerTarget: one `docker exec` per call into a running container; nothing of Gavel is installed there."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time

from gavel.target import snippets
from gavel.target.base import (
    KEEP_BYTES,
    ExecResult,
    ReadResult,
    TargetError,
    TargetGone,
    WriteResult,
    check_env,
    check_timeout,
)
from gavel.target.local import _DRAIN_GRACE_S, _Acc

_BACKSTOP_S = 10
_FILE_TIMEOUT_S = 60
_SLACK = 64 * 1024  # status line and headroom, so a snippet's payload is never cut


def _client() -> tuple[str, str]:
    """The docker binary and daemon address, fixed now: the call's env (PATH, HOME, DOCKER_*) cannot redirect them."""
    exe = shutil.which("docker")
    if exe is None:
        raise RuntimeError("docker client not found")
    host = os.environ.get("DOCKER_HOST") or subprocess.run(
        [exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        check=True, capture_output=True, text=True).stdout.strip()
    return exe, host


class DockerTarget:
    kind = "docker"
    scratch = "/tmp"

    def __init__(self, container_id: str, home: str, *, user: str | None = None):
        self.home, self._id, self._user = home, container_id, user
        exe, host = _client()
        self._docker = [exe, "-H", host]
        r = subprocess.run([*self._docker, "inspect", "--format", "{{.Image}}", container_id],
                           check=False, capture_output=True, text=True)
        if r.returncode != 0:
            raise TargetGone(f"container {container_id}: {r.stderr.strip()}")
        self.identity = {"container_id": container_id, "image_digest": r.stdout.strip()}

    async def _running(self) -> bool:
        proc = await asyncio.create_subprocess_exec(
            *self._docker, "inspect", "--format", "{{.State.Running}}", self._id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return proc.returncode == 0 and out.strip() == b"true"

    async def exec(self, argv: list[str], *, cwd: str, timeout_s: float, stdin: bytes | None = None,
                   env: dict[str, str] | None = None, keep_bytes: int = KEEP_BYTES) -> ExecResult:
        secs = check_timeout(timeout_s)
        env = check_env(env)
        if any(name.startswith("DOCKER_") for name in env):  # would reconfigure the client (TLS, config)
            raise TargetError("bad_arg", "DOCKER_* variables cannot be passed to a docker target")
        cmd = [*self._docker, "exec", "-i", *(["-u", self._user] if self._user else []), "-w", cwd,
               *[a for name in env for a in ("-e", name)],  # values only in the client's own environment
               self._id, "timeout", "-k", "5s", f"{secs}s", *argv]
        start = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *cmd, env={**os.environ, **env},
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        def kill():
            if proc.returncode is None:
                proc.kill()

        async def feed():
            try:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

        acc_out, acc_err = _Acc(keep_bytes), _Acc(keep_bytes)
        drains = [asyncio.ensure_future(acc_out.drain(proc.stdout)), asyncio.ensure_future(acc_err.drain(proc.stderr))]
        feeder = asyncio.ensure_future(feed()) if stdin is not None else None
        waiter = asyncio.ensure_future(proc.wait())
        try:
            done, _ = await asyncio.wait([waiter], timeout=secs + _BACKSTOP_S)
            backstop = not done
            kill()  # the local client only; `timeout -k` ends the command in the container
            await waiter
            await asyncio.wait(drains, timeout=_DRAIN_GRACE_S)
        except BaseException:  # includes cancel
            kill()
            raise
        finally:
            for t in [*drains, waiter, *([feeder] if feeder else [])]:
                t.cancel()
        duration = time.monotonic() - start
        code = proc.returncode
        out, err = acc_out.result(), acc_err.result()
        timed_out = backstop or (code in (124, 137) and duration >= secs)
        if code == 127 and b"chdir to cwd" in err.head:
            raise TargetError("cwd_missing", cwd)
        if code != 0 and not await self._running():
            raise TargetGone(f"container {self._id} is not running")
        return ExecResult(124 if timed_out else code, out, err, timed_out, duration)

    async def _snippet(self, script: str, path: str, *args: str, n_fields: int, stdin: bytes | None = None,
                       keep_bytes: int = KEEP_BYTES) -> tuple[list[str], bytes]:
        r = await self.exec(["/bin/sh", "-c", script, "gavel", path, *args], cwd="/", timeout_s=_FILE_TIMEOUT_S,
                            stdin=stdin, keep_bytes=keep_bytes)
        if r.timed_out:
            raise TargetError("io_error", f"{path}: timed out after {_FILE_TIMEOUT_S} s")
        try:
            status, fields, payload = snippets.parse_status(r.stdout.head)
        except TargetError:
            if not await self._running():
                raise TargetGone(f"container {self._id} is not running") from None
            raise TargetError("io_error", f"{path}: {r.stderr.head[-500:].decode('utf-8', 'replace')}") from None
        if status == "err":
            raise TargetError(fields[0], f"{path}: {fields[1]}")
        if r.exit_code != 0:  # the payload command failed after the checks passed
            raise TargetError("io_error", f"{path}: {r.stderr.head[-500:].decode('utf-8', 'replace')}")
        if len(fields) < n_fields:
            raise TargetError("io_error", f"{path}: short status line {fields!r}")
        return fields, payload

    async def read_bytes(self, path: str, *, max_bytes: int) -> ReadResult:
        fields, data = await self._snippet(snippets.READ, path, str(max_bytes), n_fields=1, keep_bytes=max_bytes + _SLACK)
        return ReadResult(data[:max_bytes], int(fields[0]), len(data) > max_bytes)

    async def write_bytes(self, path: str, data: bytes) -> WriteResult:
        fields, _ = await self._snippet(snippets.WRITE, path, str(len(data)), n_fields=2, stdin=data)
        return WriteResult(fields[0] == "1", () if fields[1] == "-" else tuple(fields[1].split(",")))

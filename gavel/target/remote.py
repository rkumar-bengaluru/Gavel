"""RemoteTarget: one local client process per call (docker exec, ssh) into a remote Linux host; nothing of Gavel is
installed there. Subclasses build the client's argv; this base spawns, feeds, drains and runs the 4.6 snippets."""

from __future__ import annotations

import asyncio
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

REMOTE: frozenset[str] = frozenset({"docker", "ssh"})

_BACKSTOP_S = 10
_FILE_TIMEOUT_S = 60
_SLACK = 64 * 1024  # status line and headroom, so a snippet's payload is never cut


class RemoteTarget:
    scratch = "/tmp"  # acceptable on disposable hosts; noted for the Broker

    def _argv(self, argv: list[str], cwd: str, secs: int, env: dict[str, str]) -> list[str]:
        raise NotImplementedError

    def _client_env(self, env: dict[str, str]) -> dict:
        raise NotImplementedError

    async def _alive(self) -> bool:
        raise NotImplementedError

    def _gone(self) -> str:
        raise NotImplementedError

    def _cwd_failed(self, code: int, err: bytes) -> bool:
        raise NotImplementedError

    async def exec(self, argv: list[str], *, cwd: str, timeout_s: float, stdin: bytes | None = None,
                   env: dict[str, str] | None = None, keep_bytes: int = KEEP_BYTES) -> ExecResult:
        secs = check_timeout(timeout_s)
        env = check_env(env)
        cmd = self._argv(argv, cwd, secs, env)
        start = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *cmd, env=self._client_env(env),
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
            kill()  # the local client only; `timeout -k` ends the command on the target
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
        if self._cwd_failed(code, err.head):
            raise TargetError("cwd_missing", cwd)
        if code != 0 and not await self._alive():
            raise TargetGone(self._gone())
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
            if not await self._alive():
                raise TargetGone(self._gone()) from None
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

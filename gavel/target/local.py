"""LocalTarget: runs on this machine with no sandbox. Tests only (part A2 adds the sandbox)."""

from __future__ import annotations

import asyncio
import errno
import os
import signal
import stat
import tempfile
import time

from gavel.target.base import (
    KEEP_BYTES,
    Captured,
    ExecResult,
    ReadResult,
    TargetError,
    WriteResult,
    check_env,
    check_timeout,
)

_CHUNK = 64 * 1024
_READ_ERRORS = {errno.ENOENT: "not_found", errno.EACCES: "permission_denied", errno.EPERM: "permission_denied",
                errno.EISDIR: "is_directory", errno.ENOTDIR: "not_a_directory", errno.ELOOP: "symlink_refused"}


def _os_error(e: OSError) -> TargetError:
    if e.errno == errno.ENOSPC:
        return TargetError("no_space", str(e))
    return TargetError(_READ_ERRORS.get(e.errno, "io_error"), str(e))


async def _drain(stream, keep: int) -> Captured:
    head, tail, total = bytearray(), b"", 0
    while chunk := await stream.read(_CHUNK):
        total += len(chunk)
        room = keep - len(head)
        if room > 0:
            head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            tail = (tail + chunk)[-keep:]  # rolling: never more than keep bytes held
    if total <= 2 * keep:  # whole stream lives in head
        return Captured(bytes(head) + tail, b"", total)
    return Captured(bytes(head), tail, total)


class LocalTarget:
    kind = "local"

    def __init__(self, home: str, *, scratch: str, unsandboxed_for_tests: bool = False):
        if unsandboxed_for_tests is not True:
            raise RuntimeError("local target needs its sandbox (part A2)")
        self.home, self.scratch = home, scratch
        self.identity = {"host": "local-test", "home": home}

    async def exec(self, argv: list[str], *, cwd: str, timeout_s: float, stdin: bytes | None = None,
                   env: dict[str, str] | None = None, keep_bytes: int = KEEP_BYTES) -> ExecResult:
        secs = check_timeout(timeout_s)
        env = check_env(env)
        start = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env={**os.environ, **env}, start_new_session=True,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError as e:
            raise TargetError("cwd_missing" if not os.path.isdir(cwd) else "not_found", str(e)) from e
        except OSError as e:
            raise _os_error(e) from e

        def kill():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        async def feed():
            try:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

        async def run():
            tasks = [_drain(proc.stdout, keep_bytes), _drain(proc.stderr, keep_bytes), proc.wait()]
            if stdin is not None:
                tasks.append(feed())
            return await asyncio.gather(*tasks)

        try:
            out, err, code, *_ = await asyncio.wait_for(run(), secs)
            timed_out = False
        except TimeoutError:
            kill()
            out, err, _ = await asyncio.gather(_drain(proc.stdout, keep_bytes), _drain(proc.stderr, keep_bytes),
                                               proc.wait())
            code, timed_out = 124, True
        except BaseException:  # includes cancel
            kill()
            await proc.wait()
            raise
        kill()  # stragglers in the group
        return ExecResult(code, out, err, timed_out, time.monotonic() - start)

    async def read_bytes(self, path: str, *, max_bytes: int) -> ReadResult:
        return await asyncio.to_thread(self._read, path, max_bytes)

    def _read(self, path: str, max_bytes: int) -> ReadResult:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            raise _os_error(e) from e
        try:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise TargetError("is_directory", path)
            data = b""
            while len(data) < max_bytes + 1:
                chunk = os.read(fd, max_bytes + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        except OSError as e:
            raise _os_error(e) from e
        finally:
            os.close(fd)
        return ReadResult(data[:max_bytes], len(data) if len(data) <= max_bytes else os.stat(path).st_size,
                          len(data) > max_bytes)

    async def write_bytes(self, path: str, data: bytes) -> WriteResult:
        return await asyncio.to_thread(self._write, path, data)

    def _write(self, path: str, data: bytes) -> WriteResult:
        try:
            old = os.lstat(path)
        except FileNotFoundError:
            old = None
        except NotADirectoryError as e:
            raise TargetError("not_a_directory", path) from e
        except OSError as e:
            raise _os_error(e) from e
        dropped: list[str] = []
        if old is not None:
            if stat.S_ISLNK(old.st_mode):
                raise TargetError("symlink_refused", path)
            if stat.S_ISDIR(old.st_mode):
                raise TargetError("is_directory", path)
            if not os.access(path, os.W_OK):
                raise TargetError("permission_denied", path)
            if (old.st_uid, old.st_gid) != (os.getuid(), os.getgid()):
                dropped.append("owner")
            if old.st_nlink > 1:
                dropped.append("hardlink")
            # shortcut: no xattr/ACL report on macOS, A2 decides
            if hasattr(os, "listxattr"):
                names = os.listxattr(path)
                if names:
                    dropped.append("xattr")
                if "system.posix_acl_access" in names:
                    dropped.append("acl")
            mode = stat.S_IMODE(old.st_mode)
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        parent = os.path.dirname(path) or "."
        tmp = None
        try:
            os.makedirs(parent, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=parent, prefix=".gavel.")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, path)
            tmp = None
            dfd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except (FileExistsError, NotADirectoryError) as e:
            raise TargetError("not_a_directory", path) from e
        except OSError as e:
            raise _os_error(e) from e
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return WriteResult(old is None, tuple(dropped))

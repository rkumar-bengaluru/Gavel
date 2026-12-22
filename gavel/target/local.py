"""LocalTarget: runs on this machine, inside the laptop sandbox (M3 A2), or unsandboxed for tests only."""

from __future__ import annotations

import asyncio
import errno
import os
import signal
import stat
import tempfile
import time

from gavel.target import procs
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
from gavel.target.roots import inside
from gavel.target.sandbox import PROTECTED_NAMES, _secrets

_CHUNK = 64 * 1024
_DRAIN_GRACE_S = 3
_READ_ERRORS = {errno.ENOENT: "not_found", errno.EACCES: "permission_denied", errno.EPERM: "permission_denied",
                errno.EISDIR: "is_directory", errno.ENOTDIR: "not_a_directory", errno.ELOOP: "symlink_refused"}


def _os_error(e: OSError) -> TargetError:
    if e.errno == errno.EPERM and procs.confined():  # inside the confirmed sandbox, EPERM is the profile's refusal
        return TargetError("sandbox_denied", f"{e.filename}: os_denied")
    if e.errno == errno.ENOSPC:
        return TargetError("no_space", str(e))
    return TargetError(_READ_ERRORS.get(e.errno, "io_error"), str(e))


def open_regular(path: str) -> int:
    """O_NONBLOCK, so a FIFO cannot block the open; anything but a regular file is refused before any read."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISDIR(mode):
            raise TargetError("is_directory", path)
        if not stat.S_ISREG(mode):
            raise TargetError("bad_arg", f"{path}: not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


class _Acc:
    """One stream's head, rolling tail and total; survives a cancelled reader."""

    def __init__(self, keep: int):
        self.keep, self.head, self.tail, self.total = keep, bytearray(), b"", 0

    async def drain(self, stream) -> None:
        while chunk := await stream.read(_CHUNK):
            self.total += len(chunk)
            room = self.keep - len(self.head)
            if room > 0:
                self.head += chunk[:room]
                chunk = chunk[room:]
            if chunk:
                self.tail = (self.tail + chunk)[-self.keep:]  # rolling: never more than keep bytes held

    def result(self) -> Captured:
        if self.total <= 2 * self.keep:  # whole stream lives in head
            return Captured(bytes(self.head) + self.tail, b"", self.total)
        return Captured(bytes(self.head), self.tail, self.total)


class LocalTarget:
    kind = "local"

    def __init__(self, home: str, *, scratch: str, unsandboxed_for_tests: bool = False, sandboxed: bool = False,
                 write_roots: tuple[str, ...] = (), path_check: bool = True, host: str = "local-test"):
        """Exactly one of the two modes; the test switches are constructor arguments only, never read elsewhere."""
        sandboxed = sandboxed is True
        if (unsandboxed_for_tests is True) == sandboxed:
            raise RuntimeError("local target needs exactly one of sandboxed and unsandboxed_for_tests")
        if sandboxed:
            procs.confirm_confined()  # "not inside the sandbox" / "sandbox does not confine signals"
        self.sandboxed, self.path_check = sandboxed, path_check is not False
        self.home, self.scratch = home, scratch
        self.write_roots = tuple(os.path.realpath(r) for r in write_roots)
        # the real home's secrets (HOME is the controller's fact: getpwuid has no Mach service in the sandbox)
        self._secrets = tuple(_secrets(os.path.expanduser("~"))) if sandboxed else ()
        self._umask = os.umask(0)  # read once, here, not from a worker thread
        os.umask(self._umask)
        self.identity = {"host": host, "home": home}

    def check_path(self, path: str, *, write: bool) -> None:
        """Sandboxed with path_check: the physical path (links followed) against the secret list, and a write
        against the write roots and the protected names. The OS profile refuses the same; this names the rule."""
        if not (self.sandboxed and self.path_check):
            return
        real = os.path.realpath(path)
        if any(inside(real, s) for s in self._secrets):
            raise TargetError("sandbox_denied", f"{path}: secret")
        if not write:
            return
        if not any(inside(real, r) for r in self.write_roots):
            raise TargetError("sandbox_denied", f"{path}: outside_write_roots")
        if any(inside(real, f"{r}/{n.rstrip('/')}") for r in self.write_roots for n in PROTECTED_NAMES):
            raise TargetError("sandbox_denied", f"{path}: protected")

    async def exec(self, argv: list[str], *, cwd: str, timeout_s: float, stdin: bytes | None = None,
                   env: dict[str, str] | None = None, keep_bytes: int = KEEP_BYTES) -> ExecResult:
        """A normal exit no longer kills the process group: callers that background processes own them."""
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

        acc_out, acc_err = _Acc(keep_bytes), _Acc(keep_bytes)
        drains = [asyncio.ensure_future(acc_out.drain(proc.stdout)), asyncio.ensure_future(acc_err.drain(proc.stderr))]
        feeder = asyncio.ensure_future(feed()) if stdin is not None else None
        waiter = asyncio.ensure_future(proc.wait())
        try:
            done, _ = await asyncio.wait([waiter], timeout=secs)
            timed_out = not done
            if timed_out:  # a normal call's background jobs keep running (ruling 4); the caller tracks them
                kill()
            await waiter
            # a descendant that left the group can hold the pipes open: bound the drain
            await asyncio.wait(drains, timeout=_DRAIN_GRACE_S)
        except BaseException:  # includes cancel
            kill()
            raise
        finally:
            for t in [*drains, waiter, *([feeder] if feeder else [])]:
                t.cancel()
        code = 124 if timed_out else proc.returncode
        return ExecResult(code, acc_out.result(), acc_err.result(), timed_out, time.monotonic() - start)

    async def read_bytes(self, path: str, *, max_bytes: int) -> ReadResult:
        return await asyncio.to_thread(self._read, path, max_bytes)

    def _read(self, path: str, max_bytes: int) -> ReadResult:
        self.check_path(path, write=False)
        try:
            fd = open_regular(path)
        except OSError as e:
            raise _os_error(e) from e
        try:
            data = b""
            while len(data) < max_bytes + 1:
                chunk = os.read(fd, max_bytes + 1 - len(data))
                if not chunk:
                    break
                data += chunk
            size = len(data) if len(data) <= max_bytes else os.fstat(fd).st_size
        except OSError as e:
            raise _os_error(e) from e
        finally:
            os.close(fd)
        return ReadResult(data[:max_bytes], size, len(data) > max_bytes)

    async def write_bytes(self, path: str, data: bytes) -> WriteResult:
        return await asyncio.to_thread(self._write, path, data)

    def _write(self, path: str, data: bytes) -> WriteResult:
        self.check_path(path, write=True)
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
                try:
                    names = os.listxattr(path)
                except OSError:  # filesystem without xattr support
                    names = []
                if names:
                    dropped.append("xattr")
                if "system.posix_acl_access" in names:
                    dropped.append("acl")
            mode = stat.S_IMODE(old.st_mode)
        else:
            mode = 0o666 & ~self._umask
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

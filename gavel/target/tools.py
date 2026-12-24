"""ToolSession: the seven tools (read_file, write_file, edit_file, shell, list_dir, stat, disk_free) on any Target.

One lock per session (ruling R10): calls of a session never overlap, so on a remote target no exec of another tool can be
taken for a shell call's survivor. The current folder and the roots are physical paths (the wrapper reports
`pwd -P`): local roots and home go through os.path.realpath; docker roots and home must be given physical.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import posixpath
import re
import shlex
import shutil
import stat as st
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from gavel.target import snippets
from gavel.target.base import EDIT_MAX_BYTES, Captured, Target, TargetError, check_timeout
from gavel.target.cwd import (
    Folder,
    Survivor,
    _group_alive,
    _peer_alive,
    kill_all_but,
    kill_every_peer,
    kill_survivors,
    run_shell,
)
from gavel.target.local import _os_error, open_regular
from gavel.target.remote import REMOTE
from gavel.target.roots import inside

READ_CAP_BYTES = 256 * 1024
DEFAULT_LIMIT = 2000
SHELL_DEFAULT_S = 120
LIST_MAX = 2000
FACTS_MAX = 1024
_SURVIVORS_MAX = 20
_STR_MAX = 200
_SLACK = 64 * 1024
_SUDO = re.compile(r"(^|[^A-Za-z0-9_-])sudo([^A-Za-z0-9_-]|$)")
REAL_TOOLS = ("read_file", "list_dir", "stat", "disk_free")
_CREDENTIALS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".docker"})
_TYPES = {"regular file": "file", "regular empty file": "file", "directory": "dir", "symbolic link": "symlink"}


@dataclass(frozen=True)
class ToolOutput:
    text: str  # always ends with the facts line
    is_error: bool
    facts: dict


def _cut(s: str) -> str:
    """Cut so the string's JSON form stays near _STR_MAX (escapes count: \\uXXXX is 6 bytes)."""
    if len(json.dumps(s)) <= _STR_MAX + 2:
        return s
    s = s[:_STR_MAX]
    while len(json.dumps(s + "\u2026")) > _STR_MAX + 2:
        s = s[:-1]
    return s + "\u2026"


def _out(body: str, is_error: bool, **facts) -> ToolOutput:
    """Builds the result; the facts line is capped here and asserted at most FACTS_MAX bytes."""
    sv = facts.get("survivors")
    if sv is not None and len(sv) > _SURVIVORS_MAX:
        facts["survivors"], facts["survivors_more"] = sv[:_SURVIVORS_MAX], len(sv) - _SURVIVORS_MAX
    facts = {k: _cut(v) if isinstance(v, str) else v for k, v in facts.items()}
    line = json.dumps({"facts": facts})
    assert len(line.encode()) <= FACTS_MAX, line
    return ToolOutput(body + ("" if not body or body.endswith("\n") else "\n") + line, is_error, facts)


def error_output(e: TargetError) -> ToolOutput:
    return _out(f"error: {e.code}: {e.detail}", True, error_code=e.code)


def _utf8(name: str, text) -> bytes:
    if not isinstance(text, str):
        raise TargetError("bad_arg", f"{name} must be a string")
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise TargetError("bad_arg", f"{name} is not valid UTF-8") from None


def _pos_int(name: str, v) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise TargetError("bad_arg", f"{name} must be a positive integer, got {v!r}")
    return v


def _name(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def _entry(b: bytes) -> str:
    """One listing line per entry: a newline in a name is shown as \\n, a backslash as \\\\."""
    return _name(b).replace("\\", "\\\\").replace("\n", "\\n")


def _show(c: Captured) -> str:
    return _name(c.head) + (f"\n[... {c.omitted} bytes omitted ...]\n" + _name(c.tail) if c.tail else "")


def _local_read_lines(path: str, offset: int, limit: int) -> tuple[int, int, list[bytes], bool]:
    """(size, lines seen, lines from offset (the last may be cut at READ_CAP_BYTES + 1), binary); streams."""
    try:
        fd = open_regular(path)
    except OSError as e:
        raise _os_error(e) from e
    try:
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if b"\0" in f.read(8192):
                return info.st_size, 0, [], True
            f.seek(0)
            n = 0
            while n < offset - 1:  # skip without holding a long line
                c = f.readline(65536)
                if not c:
                    return info.st_size, n, [], False
                while not c.endswith(b"\n") and (c := f.readline(65536)):
                    pass
                n += 1
            lines, used = [], 0
            while len(lines) < limit and used <= READ_CAP_BYTES and (line := f.readline(READ_CAP_BYTES + 1)):
                lines.append(line)
                used += len(line)
            return info.st_size, n + len(lines), lines, False
    except OSError as e:
        raise _os_error(e) from e


def _render_lines(offset: int, total: int, lines: list[bytes]) -> tuple[str, dict]:
    if offset > max(total, 1):
        return f"[offset {offset} is past the end: the file has {total} lines]", {"lines": 0, "total_lines": total}
    # local streams stop early, so `total` is a true line count only when past the end
    out, used, note, n = [], 0, "", offset
    for n, line in enumerate(lines, offset):
        if used + len(line) > READ_CAP_BYTES:
            if out:
                note = f"[truncated at 256 KiB; continue with offset={n}]"
            else:
                out.append(f"{n:>6}\t{_name(line[:READ_CAP_BYTES])}")
                note = f"[line {n} is longer than 256 KiB; first 256 KiB shown; continue with offset={n + 1}]"
            break
        out.append(f"{n:>6}\t{_name(line.removesuffix(b'\n'))}")
        used += len(line)
    text = "\n".join(out) + ("\n" + note if note else "")
    return text, {"lines": len(out), "truncated": bool(note)}


def _local_list(path: str) -> list[tuple[bytes, str, int]]:
    if os.path.islink(path):
        raise TargetError("symlink_refused", path)
    try:
        with os.scandir(path) as it:
            rows = []
            for e in it:
                m = e.stat(follow_symlinks=False)
                t = "l" if st.S_ISLNK(m.st_mode) else "d" if st.S_ISDIR(m.st_mode) else \
                    "f" if st.S_ISREG(m.st_mode) else "o"
                rows.append((os.fsencode(e.name), t, m.st_size))
            return rows
    except OSError as e:
        raise _os_error(e) from e


def _local_check(path: str, follow: bool) -> os.stat_result:
    """Mirrors the docker snippets: a symlink is refused unless `follow`; a non-symlink must be readable."""
    try:
        m = os.lstat(path)
    except OSError as e:
        raise _os_error(e) from e
    if st.S_ISLNK(m.st_mode):
        if not follow:
            raise TargetError("symlink_refused", path)
    elif not os.access(path, os.R_OK):
        raise TargetError("permission_denied", path)
    return m


class ToolSession:
    """`real=True` (ssh only) is real-server mode: REAL_TOOLS only, every path confined by _resolve to home and
    `allowed_roots`, credential folders and `deny` refused; no shell, so close() makes no target exec."""

    def __init__(self, target: Target, roots: tuple[str, ...] | None, *, real: bool = False,
                 allowed_roots: tuple[str, ...] = (), deny: tuple[str, ...] = (), keep_services: bool = False):
        if keep_services and target.kind != "docker":
            raise ValueError("keep_services is for a docker target only")
        self._keep_services = keep_services
        if real and target.kind != "ssh":
            raise ValueError("real=True is allowed only on an ssh target")
        if not real and (allowed_roots or deny):
            raise ValueError("allowed_roots and deny are for real mode only")
        if target.kind == "ssh" and not real and not target.disposable:
            raise ValueError("ssh needs real=True or a proven-disposable target")
        if roots is None and target.kind not in REMOTE:
            raise ValueError("roots=None is allowed only on a remote target")
        self.real = real
        if real:  # resolved once, on the host; Linux paths are case-sensitive
            self._fold = not target.identity["uname"].startswith("Linux ")
            self._roots = (target.home, *(self._host_realpath(target, r) for r in allowed_roots))
            self._deny = tuple(self._host_realpath(target, d) for d in deny)
        home = target.home
        if target.kind == "local":
            home, roots = os.path.realpath(home), tuple(os.path.realpath(r) for r in roots)
        self.target, self.folder = target, Folder(home, roots, home)
        self._sandboxed = getattr(target, "sandboxed", False)
        self._survivors: list[Survivor] = []
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._baseline: tuple[tuple[int, int], ...] = ()  # docker: processes alive before the first shell call

    @staticmethod
    def _host_realpath(target, p: str) -> str:
        """REALPATH at session start (sync: the constructor runs it over the ssh master); ValueError naming `p`."""
        if "," in p:
            raise ValueError(f"',' refused in a root or deny entry: {p}")
        # owner config, not checked further: a root resolving to / or into a credential folder still meets rule 3
        r = target._run(shlex.join(["/bin/sh", "-c", snippets.REALPATH, "gavel", posixpath.join(target.home, p)]))
        try:  # shortcut: _run decodes with errors=replace, so a non-UTF-8 root is refused; fine for M3
            status, _, payload = snippets.parse_status(r.stdout.encode())
        except TargetError:
            status = "err"
        if status != "ok" or r.returncode != 0:
            raise ValueError(f"not found on the host: {p}")
        if "," in (real := payload.decode().removesuffix("\n")):
            raise ValueError(f"',' refused in a root or deny entry: {p} ({real})")
        return real

    def _denied(self, p: str) -> bool:
        """Rule 3 of _resolve: a credential folder or a `.env*` component at any depth (R5), .config/gcloud, or a deny
        entry."""
        parts = (p.casefold() if self._fold else p).split("/")
        return (any(c in _CREDENTIALS for c in parts) or (".config", "gcloud") in itertools.pairwise(parts)
                or any(c.startswith(".env") for c in parts) or any(inside(p, d, fold=self._fold) for d in self._deny))

    async def _resolve(self, path) -> str:
        """Real mode: the physical path a read tool may use, in this order. (1) Lexical: the path joined to home and
        normalised must be inside home or an allowed root, else permission_denied without touching the host (so
        not_found cannot probe outside). (2) REALPATH on the host; a result outside every root is symlink_refused.
        (3) Rule 3 (_denied), on the lexical path and on the result: permission_denied. (4) The read snippet gets the
        result. So stat reports a symlink's target (never type=symlink); one leading out is symlink_refused.
        Accepted: the gap between this check and the read is a race only another user of the host could use, and a
        not_found through an in-root symlink to outside tells whether the outside path exists."""
        self._path(path)  # bad_arg checks only
        n = posixpath.normpath(posixpath.join(self.target.home, path))
        if not any(inside(n, r, fold=self._fold) for r in self._roots):
            raise TargetError("permission_denied", f"{path}: outside the allowed roots")
        if self._denied(n):
            raise TargetError("permission_denied", f"{path}: denied on a real server")
        _, data = await self._snippet(snippets.REALPATH, n)
        r = os.fsdecode(data.removesuffix(b"\n"))
        if not any(inside(r, root, fold=self._fold) for root in self._roots):
            raise TargetError("symlink_refused", f"{path}: leads outside the allowed roots")
        if self._denied(r):
            raise TargetError("permission_denied", f"{path}: denied on a real server")
        return r

    async def _p(self, path) -> str:
        return await self._resolve(path) if self.real else self._path(path)

    def _not_real(self, tool: str) -> None:
        if self.real:
            raise TargetError("bad_arg", f"{tool} is not available on a real server in M3")

    def _path(self, path) -> str:
        if not isinstance(path, str) or not path or "\0" in path:
            raise TargetError("bad_arg", f"bad path: {path!r}")
        p = posixpath.join(self.folder.current, path)
        if self._sandboxed:  # reads: the secret list; write_bytes checks writes itself
            self.target.check_path(p, write=False)
        return p

    def _prune(self) -> None:
        if self._sandboxed:
            self._survivors = [s for s in self._survivors if _peer_alive(s.pid, s.start)]
        elif self.target.kind not in REMOTE:  # a group with nobody left is dropped, so a reused id is never killed
            self._survivors = [s for s in self._survivors if _group_alive(s.pid)]

    async def _run(self, fn, *args) -> ToolOutput:
        # the call runs in a task the session owns: an anyio scope re-delivers cancel on every loop pass, and only
        # the first may reach the call, or the shielded REAP breaks and the lock is freed while it runs
        task = asyncio.ensure_future(self._locked(fn, *args))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelling():
                task.cancel()
            raise

    async def _locked(self, fn, *args) -> ToolOutput:
        async with self._lock:
            self._prune()
            try:
                return await fn(*args)
            except TargetError as e:
                return error_output(e)

    async def _snippet(self, script: str, path: str, *args: str, n_fields: int = 0, keep_bytes: int = _SLACK):
        return await self.target._snippet(script, path, *args, n_fields=n_fields, keep_bytes=keep_bytes)

    # read_file
    async def read_file(self, path: str, offset: int = 1, limit: int = DEFAULT_LIMIT) -> ToolOutput:
        return await self._run(self._read_file, path, offset, limit)

    async def _read_file(self, path, offset, limit) -> ToolOutput:
        offset, limit = _pos_int("offset", offset), _pos_int("limit", limit)
        p = await self._p(path)
        if self.target.kind in REMOTE:
            f, data = await self._snippet(snippets.READ_LINES, p, str(offset), str(limit), str(READ_CAP_BYTES),
                                          n_fields=3, keep_bytes=READ_CAP_BYTES + _SLACK)
            size, total, binary = int(f[0]), int(f[1]), f[2] == "1"
            parts = data.split(b"\n")  # on \n only, as the snippet's head/tail count lines
            lines = [x + b"\n" for x in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
        else:
            size, total, lines, binary = await asyncio.to_thread(_local_read_lines, p, offset, limit)
        if binary:
            return _out(f"binary file ({size} bytes): not shown", True, size=size, binary=True)
        text, facts = _render_lines(offset, total, lines)
        if self._sandboxed and posixpath.basename(p).casefold().startswith(".env"):
            facts["possibly_secret"] = True
        return _out(text, False, size=size, **facts)

    # write_file
    async def write_file(self, path: str, content: str) -> ToolOutput:
        return await self._run(self._write_file, path, content)

    async def _write_file(self, path, content) -> ToolOutput:
        self._not_real("write_file")
        p, data = self._path(path), _utf8("content", content)
        w = await self.target.write_bytes(p, data)
        return _out(f"wrote {len(data)} bytes to {p}" + (" (new file)" if w.created else ""), False,
                    bytes=len(data), created=w.created, metadata_dropped=list(w.metadata_dropped))

    # edit_file
    async def edit_file(self, path: str, old_text: str, new_text: str) -> ToolOutput:
        return await self._run(self._edit_file, path, old_text, new_text)

    async def _edit_file(self, path, old_text, new_text) -> ToolOutput:
        self._not_real("edit_file")
        p, old, new = self._path(path), _utf8("old_text", old_text), _utf8("new_text", new_text)
        if not old.strip():
            raise TargetError("bad_arg", "old_text is empty")
        r = await self.target.read_bytes(p, max_bytes=EDIT_MAX_BYTES)
        if r.truncated:
            raise TargetError("bad_arg", "file larger than 10 MiB: use shell")
        if (k := r.content.count(old)) != 1:
            raise TargetError("bad_arg", f"old_text found {k} times")
        data = r.content.replace(old, new, 1)
        w = await self.target.write_bytes(p, data)
        return _out(f"edited {p} ({len(data)} bytes)", False, bytes=len(data),
                    metadata_dropped=list(w.metadata_dropped))

    # shell
    async def shell(self, command: str, timeout_s: float = SHELL_DEFAULT_S) -> ToolOutput:
        """Refuses a command with `sudo` as a word on every target: it catches accidents, not a determined command
        (`s\\udo`, `$(printf sudo)`), the caveat of spec 4.4."""
        return await self._run(self._shell, command, timeout_s)

    async def _shell(self, command, timeout_s) -> ToolOutput:
        self._not_real("shell")
        secs = check_timeout(timeout_s)
        _utf8("command", command)
        if "\0" in command:
            raise TargetError("bad_arg", "command contains a NUL byte")
        if _SUDO.search(command):
            raise TargetError("bad_arg", "sudo is refused in M3")
        o = await run_shell(self.target, self.folder, command, secs)
        self._survivors += o.survivors
        self._baseline = self._baseline or o.baseline
        body = f"exit {o.exit_code}" + (f" (timed out after {secs} s)" if o.timed_out else "") + "\n"
        body += _show(o.out)
        if o.err.total:
            body += ("" if body.endswith("\n") else "\n") + "stderr:\n" + _show(o.err)
        if o.error:
            body += ("" if body.endswith("\n") else "\n") + f"[{o.error}: the folder is now {o.cwd_after}]"
        hint = {}
        if self._sandboxed and b"Operation not permitted" in o.err.head + o.err.tail:  # ruling 6: a hint only
            hint["sandbox_denied"] = True
        return _out(body, o.error is not None, exit_code=o.exit_code, timed_out=o.timed_out,
                    cwd_before=o.cwd_before, cwd_after=o.cwd_after, stdout_bytes=o.out.total,
                    stderr_bytes=o.err.total, survivors=[s.pid for s in o.survivors], error_code=o.error, **hint)

    # list_dir
    async def list_dir(self, path: str = ".") -> ToolOutput:
        return await self._run(self._list_dir, path)

    async def _list_dir(self, path) -> ToolOutput:
        """Real mode shows an entry that rule 3 denies as `denied <name>`, without its size."""
        p = await self._p(path)
        if self.target.kind in REMOTE:
            _, data = await self._snippet(snippets.LIST_DIR, p, keep_bytes=64 * 1024 * 1024)
            rows = []
            # shortcut: a listing over 64 MiB loses its cut last record, fine for one folder
            for rec in data.split(b"\0"):
                if rec.count(b" ") >= 2:
                    t, size, name = rec.split(b" ", 2)
                    rows.append((name, t.decode() if t in (b"f", b"d", b"l") else "o", int(size)))
        else:
            rows = await asyncio.to_thread(_local_list, p)
        rows.sort()
        lines = [f"denied {_entry(name)}" if self.real and self._denied(posixpath.join(p, os.fsdecode(name)))
                 else f"{t} {size} {_entry(name)}" for name, t, size in rows[:LIST_MAX]]
        if len(rows) > LIST_MAX:
            lines.append(f"[{len(rows) - LIST_MAX} more entries]")
        return _out("\n".join(lines), False, entries=len(rows), shown=min(len(rows), LIST_MAX))

    # stat
    async def stat(self, path: str) -> ToolOutput:
        return await self._run(self._stat, path)

    async def _stat(self, path) -> ToolOutput:
        p = await self._p(path)
        if self.target.kind in REMOTE:
            _, data = await self._snippet(snippets.STAT, p)
            try:
                kind, size, mode, mtime = data.decode("utf-8", "replace").strip().rsplit("|", 3)
                t, size, mode, mtime = _TYPES.get(kind, "other"), int(size), f"{int(mode, 8):03o}", int(mtime)
            except ValueError:
                raise TargetError("io_error", f"{p}: unparseable stat output") from None
        else:
            m = await asyncio.to_thread(_local_check, p, True)
            t = "symlink" if st.S_ISLNK(m.st_mode) else "dir" if st.S_ISDIR(m.st_mode) else \
                "file" if st.S_ISREG(m.st_mode) else "other"
            size, mode, mtime = m.st_size, f"{st.S_IMODE(m.st_mode):03o}", int(m.st_mtime)
        iso = datetime.fromtimestamp(mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return _out(f"type={t} size={size} mode={mode} mtime={iso}", False, type=t, size=size, mode=mode,
                    mtime=mtime)

    # disk_free
    async def disk_free(self, path: str = ".") -> ToolOutput:
        return await self._run(self._disk_free, path)

    async def _disk_free(self, path) -> ToolOutput:
        p = await self._p(path)
        if self.target.kind in REMOTE:
            _, data = await self._snippet(snippets.DISK_FREE, p)
            try:
                total, used, free = (int(v) for v in data.decode().splitlines()[1].split())
            except (IndexError, ValueError):
                raise TargetError("io_error", f"{p}: unparseable df output") from None
        else:
            await asyncio.to_thread(_local_check, p, False)
            try:
                total, used, free = await asyncio.to_thread(shutil.disk_usage, p)
            except OSError as e:
                raise _os_error(e) from e
        return _out(f"total={total} used={used} free={free}", False, total=total, used=used, free=free)

    async def close(self) -> None:
        """Ends every background job the session's shell calls left (ruling 4); safe to call twice. Calls in flight
        or queued are cancelled first (each REAPs its own processes). Docker then kills every process that was not
        alive before the session's first shell call (R14), so a job's child left behind when its parent exited
        between calls goes too; local kills the survivors' process groups only (accepted A1 limit, ruling R6); the
        sandboxed laptop KILLs every sandbox peer until none is left, for at most 3 s (M3 A2 ruling 3); real mode
        makes no target exec. Last, a target with a close() is closed (ssh: `ssh -O exit`)."""
        if self._sandboxed:  # first, before any reap's 2 s TERM grace: the SDK TERMs the server 2 s after stdin closes
            await kill_every_peer()
        tasks = list(self._tasks)
        for t in tasks:
            if not t.cancelling():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            async with self._lock:
                if self.real:  # no shell, so nothing to reap or sweep: zero target execs
                    return
                if self._sandboxed:  # ruling 3: every process of this sandbox instance but the server goes, again
                    self._survivors = []
                    if left := await kill_every_peer():  # nobody outside can list them: say so and fail the server
                        print(f"sandbox peers left: {left}", file=sys.stderr, flush=True)
                        os._exit(3)
                    return
                self._prune()
                survivors, self._survivors = self._survivors, []
                if self._keep_services:  # the container is the boundary; its owner removes it after grading
                    return
                await kill_survivors(self.target, survivors)
                # remote only (local keeps today's limit: process groups only, ruling R6 / ruling 4); on ssh only a
                # disposable host is swept, since there it reaches every process of the login user
                if self._baseline and (self.target.kind != "ssh" or self.target.disposable):
                    await kill_all_but(self.target, self._baseline)
        finally:  # a failed sweep still ends the connection
            if (close := getattr(self.target, "close", None)) is not None:
                await close()

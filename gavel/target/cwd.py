"""The `shell` wrapper: a per-call folder on the target, folder tracking across calls, and background jobs.

A background job lives as long as its parent (owner's ruling 4): it keeps running after a normal call and is
reported as a survivor; it is killed with the call when the call is killed (timeout, backstop, cancel); the
session kills the survivors when it ends (`kill_survivors`). Processes get TERM, then KILL after 2 s.

On the sandboxed laptop (M3 A2 ruling 3) a call's processes are the sandbox peers that did not exist before it
(`procs.sandbox_peers`, pid and start time): its survivors, and what a killed call kills.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shlex
import shutil
import signal
import time
from dataclasses import dataclass

from gavel.target import procs, snippets
from gavel.target.base import KEEP_BYTES, Captured, Target, TargetError
from gavel.target.remote import REMOTE

_KEEP = 4 * KEEP_BYTES + 64 * 1024  # two streams' head and tail plus the status lines: never cut
_REAP_TIMEOUT_S = 30

# INNER (bash): its stdout is $d/report (OUTER's redirect), never the pipe back to the controller, so a job that
# inherits bash's saved descriptors cannot hold the call. The report runs from the EXIT trap, so it also runs when
# the command calls `exit`; a command that ran to its end is reported directly, so a `trap ... EXIT` of its own
# cannot take the report away. The folder line is printed only then.
_INNER_HEAD = r"""
__g_cwd=$1 __g_m=$2 __g_d=$3 __g_x=$4
set --
__g_fin= __g_missing= __g_done=
__g_report() {
  set +eufC; set +o pipefail; trap - ERR; IFS=$' \t\n'; PATH=/usr/bin:/bin:$PATH
  unset -f cat head tail wc ps printf read kill pwd 2>/dev/null
  exec >|"$__g_d/report" 2>/dev/null </dev/null
  if [ -n "$__g_missing" ]; then printf 'cwd_missing\n'; else
    __g_emit out "$__g_d/out"
    __g_emit err "$__g_d/err"
"""
# The docker survivor scan: with no `before` list it lists nothing (fail safe); PID 1 and INNER's own ancestry are
# never listed, whatever `before` says. It then echoes `before` as `b pid start` lines (the session baseline, R14).
_SCAN = r"""
    if [ "$(tail -n 1 "$__g_d/before" 2>/dev/null)" = end ]; then
      __g_b="
$(cat "$__g_d/before")
"
      __g_o=$PPID
      __g_a=" 1 $$ "; __g_r=$$
      while __g_st "$__g_r" && [ "$__g_P" -gt 1 ]; do __g_a="$__g_a$__g_P "; __g_r=$__g_P; done
      for __g_f in /proc/[0-9]*; do
        __g_p=${__g_f#/proc/}
        case $__g_a in *" $__g_p "*) continue ;; esac
        __g_st "$__g_p" || continue
        [ "$__g_S" = Z ] && continue
        __g_t=$__g_T __g_c=$__g_C
        __g_ours "$__g_p" || continue
        printf 's %s %s %s\n' "$__g_p" "$__g_t" "$__g_c"
      done
      while read -r __g_p __g_t; do [ "$__g_p" = end ] || printf 'b %s %s\n' "$__g_p" "$__g_t"; done \
        <"$__g_d/before"
    fi
"""
_INNER_LOCAL = r"""
    printf 'g %s\n' $(ps -o pgid= -p $$)
"""
_INNER_TAIL = r"""
    if [ -n "$__g_fin" ] && __g_w=$(pwd -P 2>/dev/null); then printf '\n%s%s' "$__g_m" "$__g_w"; fi
  fi
  printf '\ndone %s\n' "$__g_rc"
}
trap '__g_rc=$?; [ -n "$__g_done" ] || __g_report' EXIT
cd -- "$__g_cwd" 2>/dev/null || { __g_missing=1; exit 1; }
{ eval "$__g_x"; } >"$__g_d/out" 2>"$__g_d/err" </dev/null
__g_rc=$?
__g_fin=1
__g_report
__g_done=1
exec >/dev/null 2>&1
exit $__g_rc
"""

# OUTER (/bin/sh): owns the call's folder; on docker it first lists the processes alive now (`pid start`),
# excluding itself, then a last line `end`: a list without it (scratch full) is never promoted, and REAP and the scan
# take a `before` without it as absent. A scratch write that fails ends the call as `scratch <code>` (dash says
# "I/O error" for ENOSPC, so GNU head's message tells no_space). It removes the folder only when INNER finished its
# report; otherwise REAP does.
_SCRATCH_FAIL = r"""
__g_fail() {
  case $(head -c 1 /dev/zero 2>&1 >>"$1") in
    *"No space left"*) echo 'scratch no_space' ;;
    *) echo 'scratch io_error' ;;
  esac
  rm -rf -- "$d"; exit 125
}
"""
_BEFORE = r"""
{
  for f in /proc/[0-9]*; do
    p=${f#/proc/}
    [ "$p" = $$ ] && continue
    __g_st "$p" && printf '%s %s\n' "$p" "$__g_T"
  done
  echo end
} >"$d/before.tmp" 2>/dev/null
[ "$(tail -n 1 "$d/before.tmp" 2>/dev/null)" = end ] || __g_fail "$d/before.tmp"
mv -- "$d/before.tmp" "$d/before" || __g_fail "$d/before"
"""


def _outer(kind: str) -> str:
    # "sandbox": the local wrapper without its `ps` line (ps cannot run inside); survivors come from the peers
    inner = snippets.PROC_STAT + snippets.EMIT_STREAM + _INNER_HEAD \
        + {"docker": _SCAN, "local": _INNER_LOCAL}.get(kind, "") + _INNER_TAIL
    me = "outer" if kind == "docker" else "pgid"
    return (snippets.PROC_STAT + _SCRATCH_FAIL + 'd=$4/.gavel-$3\nmkdir -m 700 -- "$d" 2>/dev/null || __g_fail "$d"\n'
            + f'echo $$ >"$d/{me}" 2>/dev/null || __g_fail "$d/{me}"\n'
            + (_BEFORE if kind == "docker" else "")
            + f'/bin/bash --noprofile --norc -c {shlex.quote(inner)} gavel "$1" "$2" "$d" "$5" '
            + '>"$d/report" 2>/dev/null </dev/null\n'
            + 'rc=$?\ncat "$d/report"\n'
            + 'case $(tail -c 12 "$d/report") in *"\ndone "*) rm -rf -- "$d" ;; esac\nexit $rc\n')


def wrap(command: str, cwd: str, marker: str, call_id: str, scratch: str, *, kind: str = "docker") -> list[str]:
    """kind "docker" tracks processes by /proc; "local" by the call's process group; "sandbox" not at all."""
    return ["/bin/sh", "-c", _outer(kind), "gavel", cwd, marker, call_id, scratch, command]


@dataclass(frozen=True)
class Survivor:
    pid: int  # local: the call's process group id
    start: int  # docker: start time from /proc; local: 0
    comm: str


@dataclass(frozen=True)
class Parsed:
    out: Captured
    err: Captured
    survivors: list[Survivor]
    folder: str | None
    done: int | None = None  # the command's exit code; None when the answer has no `done` line
    cwd_missing: bool = False
    baseline: tuple[tuple[int, int], ...] = ()  # docker: the call's `before` list, (pid, start) pairs


_EMPTY = Captured(b"", b"", 0)


def _stream(buf: bytes, pos: int, name: bytes) -> tuple[Captured, int]:
    nl = buf.index(b"\n", pos)
    word, _, size = buf[pos:nl].partition(b" ")
    if word != name:
        raise ValueError(name)
    total, pos = int(size), nl + 1
    if total <= 2 * KEEP_BYTES:
        data = buf[pos:pos + total]
        if len(data) != total:
            raise ValueError("short stream")
        return Captured(data, b"", total), pos + total
    head, tail = buf[pos:pos + KEEP_BYTES], buf[pos + KEEP_BYTES:pos + 2 * KEEP_BYTES]
    if len(tail) != KEEP_BYTES:
        raise ValueError("short stream")
    return Captured(head, tail, total), pos + 2 * KEEP_BYTES


def parse(stdout: bytes, marker: str) -> Parsed:
    """Streams by their sizes, then survivors, the folder (the last line starting with the marker) and `done`.
    A malformed answer parses as nothing, with no `done` line: the caller treats it as a call that died."""
    if stdout.startswith(b"cwd_missing\n"):
        return Parsed(_EMPTY, _EMPTY, [], None, _done(stdout), True)
    try:
        out, pos = _stream(stdout, 0, b"out")
        err, pos = _stream(stdout, pos, b"err")
    except ValueError:
        return Parsed(_EMPTY, _EMPTY, [], None)
    rest = stdout[pos:]
    code = _done(rest)
    if code is not None:
        rest = rest[:rest.rfind(b"\ndone ")]
    folder = None
    at = rest.rfind(b"\n" + marker.encode())
    if at >= 0:
        folder = rest[at + 1 + len(marker):].decode("utf-8", "surrogateescape")
        rest = rest[:at]
    survivors, baseline = [], []
    for line in rest.split(b"\n"):
        f = line.decode("utf-8", "replace").split(" ", 3)
        if f[0] == "s" and len(f) == 4 and f[1].isdigit() and f[2].isdigit():
            survivors.append(Survivor(int(f[1]), int(f[2]), f[3]))
        elif f[0] == "g" and len(f) == 2 and f[1].isdigit():
            survivors.append(Survivor(int(f[1]), 0, "group"))
        elif f[0] == "b" and len(f) == 3 and f[1].isdigit() and f[2].isdigit():
            baseline.append((int(f[1]), int(f[2])))
    return Parsed(out, err, survivors, folder, code, baseline=tuple(baseline))


def _done(buf: bytes) -> int | None:
    at = buf.rfind(b"done ")
    if at < 0 or (at > 0 and buf[at - 1:at] != b"\n"):
        return None
    word = buf[at + 5:].rstrip(b"\n")
    return int(word) if word.isdigit() and buf.endswith(b"\n") else None


@dataclass
class Folder:
    home: str
    roots: tuple[str, ...] | None
    current: str

    def next(self, reported: str | None, cwd_missing: bool) -> str | None:
        """Moves to the reported folder; returns the error code when it resets to home instead."""
        if cwd_missing:
            self.current = self.home
            return "cwd_missing"
        if reported is None:
            return None
        if self.roots is not None and not any(
                reported == r or reported.startswith(r.rstrip("/") + "/") for r in self.roots):
            self.current = self.home
            return "cwd_outside_roots"
        self.current = reported
        return None


@dataclass(frozen=True)
class ShellOutcome:
    exit_code: int
    out: Captured
    err: Captured
    timed_out: bool
    survivors: list[Survivor]
    cwd_before: str
    cwd_after: str
    error: str | None
    baseline: tuple[tuple[int, int], ...] = ()


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


async def _kill_groups(pgids: list[int]) -> None:
    pgids = [g for g in pgids if g > 1]
    for g in pgids:
        try:
            os.killpg(g, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(20):
        if not any(_group_alive(g) for g in pgids):
            return
        await asyncio.sleep(0.1)
    for g in pgids:
        try:
            os.killpg(g, signal.SIGKILL)
        except OSError:
            pass


def _read_stream(path: str) -> Captured:
    try:
        with open(path, "rb") as f:
            total = os.fstat(f.fileno()).st_size
            if total <= 2 * KEEP_BYTES:
                data = f.read(total)
                return Captured(data, b"", len(data))
            head = f.read(KEEP_BYTES)
            f.seek(-KEEP_BYTES, os.SEEK_END)
            return Captured(head, f.read(KEEP_BYTES), total)
    except OSError:
        return _EMPTY


def _read_pgid(path: str) -> int | None:
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


async def _reap(target: Target, call_id: str) -> tuple[Captured, Captured]:
    """Kills what the call started and returns what it wrote; removes its folder."""
    if target.kind in REMOTE:
        r = await target.exec(["/bin/sh", "-c", snippets.REAP, "gavel", call_id, target.scratch], cwd="/",
                              timeout_s=_REAP_TIMEOUT_S, keep_bytes=_KEEP)
        p = parse(r.stdout.head, secrets.token_hex(16))
        return p.out, p.err
    d = os.path.join(target.scratch, f".gavel-{call_id}")
    pgid = _read_pgid(os.path.join(d, "pgid"))
    if pgid is not None:
        await _kill_groups([pgid])
    out, err = _read_stream(os.path.join(d, "out")), _read_stream(os.path.join(d, "err"))
    shutil.rmtree(d, ignore_errors=True)
    return out, err


def _peer_alive(pid: int, start: int) -> bool:
    return procs.start_time(pid) == start


async def kill_new_peers(old: set[tuple[int, int]]) -> None:
    """Sandboxed laptop: TERMs every peer not in `old`, then KILLs what is left after 2 s."""
    new = [p for p in procs.sandbox_peers() if p not in old]
    procs.kill_peers(new, signal.SIGTERM)
    for _ in range(20):
        if not (new := [p for p in new if _peer_alive(*p)]):
            return
        await asyncio.sleep(0.1)
    procs.kill_peers(new, signal.SIGKILL)


async def kill_every_peer(limit_s: float = 3) -> int:
    """Sandboxed laptop, session end: KILL to every peer at once until none is left, for at most `limit_s` (the
    SDK TERMs the server 2 s after closing stdin: a slower close would orphan processes nobody outside can list).
    Returns how many peers are still left."""
    end = time.monotonic() + limit_s
    while (peers := procs.sandbox_peers()) and time.monotonic() < end:
        procs.kill_peers(peers, signal.SIGKILL)
        await asyncio.sleep(0.05)
    return len(procs.sandbox_peers()) if peers else 0


async def run_shell(target: Target, folder: Folder, command: str, timeout_s: float) -> ShellOutcome:
    marker, call_id = secrets.token_hex(16), secrets.token_hex(8)
    before = folder.current
    sandboxed = getattr(target, "sandboxed", False)
    old = set(procs.sandbox_peers()) if sandboxed else set()
    kind = "sandbox" if sandboxed else "docker" if target.kind in REMOTE else target.kind
    argv = wrap(command, before, marker, call_id, target.scratch, kind=kind)

    async def reap():
        out_err = await _reap(target, call_id)
        if sandboxed:
            await kill_new_peers(old)
        return out_err

    try:
        r = await target.exec(argv, cwd="/", timeout_s=timeout_s, keep_bytes=_KEEP)
    except asyncio.CancelledError:
        await asyncio.shield(reap())
        raise
    if r.stdout.head.startswith(b"scratch ") and not r.timed_out:
        code = "no_space" if r.stdout.head.startswith(b"scratch no_space") else "io_error"
        raise TargetError(code, f"cannot write the call's folder under {target.scratch}")
    p = parse(r.stdout.head, marker)
    if r.timed_out or p.done is None:
        out, err = await reap()
        return ShellOutcome(124 if r.timed_out else r.exit_code, out, err, r.timed_out, [], before, before, None)
    survivors = p.survivors
    if sandboxed:
        survivors = [Survivor(pid, start, "peer") for pid, start in procs.sandbox_peers() if (pid, start) not in old]
    elif target.kind not in REMOTE:  # a group with nobody left is dropped now, so a reused id is never killed later
        survivors = [s for s in survivors if _group_alive(s.pid)]
    error = folder.next(p.folder, p.cwd_missing)
    return ShellOutcome(p.done, p.out, p.err, False, survivors, before, folder.current, error, p.baseline)


async def kill_survivors(target: Target, survivors: list[Survivor]) -> None:
    if not survivors:
        return
    if target.kind in REMOTE:
        await target.exec(["/bin/sh", "-c", snippets.KILL, "gavel", *[str(v) for s in survivors
                                                                       for v in (s.pid, s.start)]],
                          cwd="/", timeout_s=_REAP_TIMEOUT_S)
    else:
        await _kill_groups([s.pid for s in survivors if _group_alive(s.pid)])


async def kill_all_but(target: Target, baseline: tuple[tuple[int, int], ...]) -> None:
    """Remote, at session end (R14): kills every process not in `baseline` (pid and start time), so a job's child
    that outlived its parent between calls goes too; never PID 1 or this exec's own ancestry. Over SSH it signals
    every process the login user may signal that started after the baseline and is not its own ancestor, other
    logins of the account included, so it must be replaced before any non-disposable host gets `shell`."""
    await target.exec(["/bin/sh", "-c", snippets.KILL_ALL_BUT, "gavel", *[str(v) for b in baseline for v in b]],
                      cwd="/", timeout_s=_REAP_TIMEOUT_S)

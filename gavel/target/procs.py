"""macOS process listing through libproc, and the sandbox peer sweep (M3 A2, ruling 3).

Inside the laptop sandbox `kill(pid, 0)` succeeds only for processes of the same sandbox instance, so "every process
I may signal, minus myself" is what this session started. Outside a sandbox it reaches hundreds of the laptop's
processes: listing is fine anywhere, but `kill_peers` signals only once a sandboxed LocalTarget proved signals
confined (`confirm_confined`).
"""

from __future__ import annotations

import ctypes
import functools
import os

from gavel.target.sandbox import in_sandbox

_PROC_PIDTBSDINFO = 3
_SZOMB = 5


class _BsdInfo(ctypes.Structure):  # struct proc_bsdinfo, <sys/proc_info.h>
    _fields_ = [("flags", ctypes.c_uint32), ("status", ctypes.c_uint32), ("xstatus", ctypes.c_uint32),
                ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("ids", ctypes.c_uint32 * 6),
                ("rfu_1", ctypes.c_uint32), ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
                ("nfiles", ctypes.c_uint32), ("pgid", ctypes.c_uint32), ("pjobc", ctypes.c_uint32),
                ("e_tdev", ctypes.c_uint32), ("e_tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32),
                ("start_tvsec", ctypes.c_uint64), ("start_tvusec", ctypes.c_uint64)]


assert ctypes.sizeof(_BsdInfo) == 136


@functools.cache
def _lib():
    """libproc, bound on first use: `--kind docker` imports this module on Linux, which has no libproc."""
    lib = ctypes.CDLL(None)
    lib.proc_listallpids.argtypes, lib.proc_listallpids.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidinfo.restype = ctypes.c_int
    return lib


_confined = False  # set only by confirm_confined


def _info(pid: int) -> _BsdInfo | None:
    info = _BsdInfo()
    n = _lib().proc_pidinfo(pid, _PROC_PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info))
    return info if n == ctypes.sizeof(info) else None


def start_time(pid: int) -> int | None:
    """Start time in microseconds since the epoch; None when the process is gone (or not visible)."""
    info = _info(pid)
    return None if info is None else info.start_tvsec * 1_000_000 + info.start_tvusec


def _all_pids() -> list[int]:
    n = _lib().proc_listallpids(None, 0) + 64
    while True:
        buf = (ctypes.c_int * n)()
        got = _lib().proc_listallpids(buf, ctypes.sizeof(buf))
        if got < n:
            return [p for p in buf[:max(got, 0)] if p > 0]
        n *= 2


def sandbox_peers() -> list[tuple[int, int]]:
    """(pid, start_time_us) of every live process `kill(pid, 0)` may signal, minus the caller; zombies skipped."""
    me, out = os.getpid(), []
    for pid in _all_pids():
        if pid == me:
            continue
        try:
            os.kill(pid, 0)
        except OSError:
            continue
        info = _info(pid)
        if info is not None and info.status != _SZOMB:
            out.append((pid, info.start_tvsec * 1_000_000 + info.start_tvusec))
    return out


def confirm_confined() -> None:
    """The start-up probes of a sandboxed target; on success the peer sweep is allowed in this process."""
    global _confined
    if not in_sandbox():
        raise RuntimeError("not inside the sandbox")
    ppid = os.getppid()
    try:
        if ppid > 1:  # kill(1, 0) is refused to any non-root process: it proves nothing
            os.kill(ppid, 0)
    except PermissionError:
        _confined = True
        return
    except ProcessLookupError:
        pass
    raise RuntimeError("sandbox does not confine signals")


def confined() -> bool:
    return _confined


def kill_peers(pids: list[tuple[int, int]], sig: int) -> None:
    """Signals each (pid, start) still the same process; never pid <= 1, itself, its parent, or anything older."""
    if not _confined:
        raise RuntimeError("peer sweep needs a confining sandbox")
    me, parent = os.getpid(), os.getppid()
    mine = start_time(me)
    for pid, start in pids:
        if pid <= 1 or pid in (me, parent) or mine is None or start < mine or start_time(pid) != start:
            continue
        try:
            os.kill(pid, sig)
        except OSError:
            pass

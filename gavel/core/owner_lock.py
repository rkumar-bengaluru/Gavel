"""A run's owner lock (M4b-1 D19): an exclusive OS lock on `<run_dir>/.owner.lock` for the run's whole life.

The OS drops the lock when the process dies, so another run knows an owner is dead without a PID: an open ledger
entry is inheritable only when its run's lock can be taken. msvcrt.locking on Windows (a byte-range lock: it
conflicts across handles, in one process too), fcntl.flock elsewhere, as WinSim's state-file lock (D17).
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Self

LOCK_NAME = ".owner.lock"
_HELD: set[str] = set()  # the lock files this process holds now through an entered OwnerLock (held_here)


def _lock(f: IO[bytes]) -> None:
    """Take an exclusive, non-blocking lock on byte 0 of f. OSError when another handle holds it."""
    f.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(f: IO[bytes]) -> None:
    """Release byte 0 before the handle closes (on Windows closing alone leaves the release to the OS, later)."""
    if sys.platform == "win32":
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def exclusive(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on the lock file `path` (made if needed) for the with block; OSError at once when
    another handle holds it. WinSimEnv.revert holds WinSim's `<state-file>.lock` so while it writes (D21, F28)."""
    f = open(Path(path), "a+b")  # noqa: SIM115 - closed below; closing releases the lock
    try:
        _lock(f)
        try:
            yield
        finally:
            _unlock(f)
    finally:
        f.close()


def lock_is_held(path: Path) -> bool:
    """Whether some live handle holds the lock file `path`: try a non-blocking lock and release it at once. A lock
    file that does not exist is not held (its owner never took it, or its folder is gone)."""
    path = Path(path)
    if not path.is_file():
        return False
    try:
        f = open(path, "r+b")  # noqa: SIM115 - closed below; closing releases a lock taken here
    except OSError:
        return True  # it exists but cannot be opened: assume a live owner (fail closed: nothing is adopted)
    try:
        try:
            _lock(f)
        except OSError:
            return True
        _unlock(f)
        return False
    finally:
        f.close()


class OwnerLock:
    """`with OwnerLock(run_dir):` holds `<run_dir>/.owner.lock` exclusively (the folder is made if needed). Entering
    raises OSError when another live run holds it."""

    def __init__(self, run_dir: Path) -> None:
        self.path = Path(run_dir) / LOCK_NAME
        self._f: IO[bytes] | None = None
        self._held_key: str | None = None  # the resolved lock path held_here knows it by, fixed at acquire

    def acquire(self) -> Self:
        if self._f is not None:
            raise RuntimeError("the owner lock is already held by this object")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")  # noqa: SIM115 - held until release()
        try:
            _lock(f)
        except BaseException:
            f.close()
            raise
        self._f = f
        self._held_key = str(self.path.resolve())  # resolved once: a later chdir cannot make release miss it
        _HELD.add(self._held_key)
        return self

    def release(self) -> None:
        if self._f is not None:
            if self._held_key is not None:
                _HELD.discard(self._held_key)
                self._held_key = None
            try:
                _unlock(self._f)
            finally:
                self._f.close()  # closing the handle releases the lock
                self._f = None

    def __enter__(self) -> Self:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()

    @staticmethod
    def held_here(run_dir: Path) -> bool:
        """Whether this process holds `<run_dir>/.owner.lock` through an entered OwnerLock (fix round 1: what a
        ledger store's executor requires)."""
        return str((Path(run_dir) / LOCK_NAME).resolve()) in _HELD

    @staticmethod
    def is_held(run_dir: Path) -> bool:
        """Whether a live run holds `<run_dir>/.owner.lock` (a non-blocking try, released at once)."""
        return lock_is_held(Path(run_dir) / LOCK_NAME)

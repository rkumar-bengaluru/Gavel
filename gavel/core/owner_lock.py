"""A run's owner lock (M4b-1 D19): an exclusive OS lock on `<run_dir>/.owner.lock` for the run's whole life.

The OS drops the lock when the process dies, so another run knows an owner is dead without a PID: an open ledger
entry is inheritable only when its run's lock can be taken. msvcrt.locking on Windows (a byte-range lock: it
conflicts across handles, in one process too), fcntl.flock elsewhere, as WinSim's state-file lock (D17).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO, Self

LOCK_NAME = ".owner.lock"


def _lock(f: IO[bytes]) -> None:
    """Take an exclusive, non-blocking lock on byte 0 of f. OSError when another handle holds it."""
    f.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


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
        _lock(f)
    except OSError:
        return True
    finally:
        f.close()
    return False


class OwnerLock:
    """`with OwnerLock(run_dir):` holds `<run_dir>/.owner.lock` exclusively (the folder is made if needed). Entering
    raises OSError when another live run holds it."""

    def __init__(self, run_dir: Path) -> None:
        self.path = Path(run_dir) / LOCK_NAME
        self._f: IO[bytes] | None = None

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
        return self

    def release(self) -> None:
        if self._f is not None:
            self._f.close()  # closing the handle releases the lock
            self._f = None

    def __enter__(self) -> Self:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()

    @staticmethod
    def is_held(run_dir: Path) -> bool:
        """Whether a live run holds `<run_dir>/.owner.lock` (a non-blocking try, released at once)."""
        return lock_is_held(Path(run_dir) / LOCK_NAME)

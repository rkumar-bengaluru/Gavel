"""The laptop controller (M3 A2): refusals, snapshot and spec before an attempt; restore or discard after it.

Host-side git runs only in prepare (roots.git_warning, over the owner's trusted state). finish never runs git: it
compares the git inventory taken before the attempt with one read now (rulings R10, R11).
"""

from __future__ import annotations

import functools
import hashlib
import os
import stat
import subprocess
from dataclasses import dataclass

from gavel.target import snapshot as snap
from gavel.target.roots import RootRefused, check_roots, git_warning
from gavel.target.sandbox import gavel_reads, profile_hash
from gavel.tools.servers import SANDBOX_EXEC, ServerSpec, real_home, target_spec


def run_layout(court_home: str, run_id: str) -> snap.RunDirs:
    """<court_home>/runs/<run_id> with scratch/ and snap/, every folder created 0o700; physical paths."""
    run_dir = os.path.join(os.path.realpath(court_home), "runs", run_id)
    dirs = snap.RunDirs(run_dir, os.path.join(run_dir, "scratch"), os.path.join(run_dir, "snap"))
    for d in (os.path.dirname(os.path.dirname(run_dir)), os.path.dirname(run_dir), *vars(dirs).values()):
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            os.mkdir(d, 0o700)
            continue
        if not stat.S_ISDIR(st.st_mode):  # a link or file left there is never used, nor written through
            raise RuntimeError(f"not a real folder: {d}")
    return dirs


@functools.cache
def host_fact() -> str:
    """`mac:` + the first 16 hex of SHA-256 of the IOPlatformUUID (plan ruling 7)."""
    out = subprocess.run(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True,
                         check=True, timeout=30).stdout
    [uuid] = [line.split('"')[-2] for line in out.splitlines() if '"IOPlatformUUID"' in line]
    return "mac:" + hashlib.sha256(uuid.encode()).hexdigest()[:16]


@functools.cache
def os_fact() -> str:
    return subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True, text=True, check=True,
                          timeout=30).stdout.strip()


@dataclass(frozen=True)
class LaptopAttempt:
    spec: ServerSpec
    snapshot: snap.Snapshot | None
    undo: str
    warnings: tuple[str, ...]
    dirs: snap.RunDirs
    roots: tuple[str, ...]
    git_before: str  # <run_dir>/git-before-<attempt>.json: the baseline survives a controller restart (R19)

    def restore(self) -> snap.RestoreResult:
        """Put the roots back from the snapshot; the caller has stopped the server first. Scratch is emptied only
        by finish: part C calls restore() and then finish(clean=True)."""
        if self.snapshot is None:
            raise RuntimeError(f"no snapshot to restore ({self.undo})")
        return snap.restore(self.snapshot)

    def finish(self, clean: bool) -> tuple[str, ...]:
        """clean: discard the snapshot, empty scratch and remove the git baseline; not clean: keep everything. These
        keep everything whatever `clean` says: a root no longer a real folder at its physical path
        (`root_replaced`; the git inventory is skipped, it would walk the replacement), an unreadable baseline
        (`git_baseline_unreadable`), a planted or changed git repository (`planted_git:<paths>`), a new symlink
        into a sandbox-writable place (`symlink_out:<rel> -> <target>`). Returns the warnings; () when none."""
        for r in self.roots:
            try:
                real = stat.S_ISDIR(os.lstat(r).st_mode) and os.path.realpath(r) == r
            except OSError:
                real = False
            if not real:
                return ("root_replaced",)
        try:
            before = snap.load_git_inventory(self.git_before)
        except (OSError, ValueError, TypeError):
            return ("git_baseline_unreadable",)
        changes = snap.git_changes(before, snap.git_inventory(self.roots, writable=(self.dirs.scratch,)))
        links = [c.removeprefix("symlink-out:") for c in changes if c.startswith("symlink-out:")]
        planted = [c for c in changes if not c.startswith("symlink-out:")]
        if changes:
            return (*(("planted_git:" + ",".join(planted),) if planted else ()), *(f"symlink_out:{x}" for x in links))
        if clean:
            os.unlink(self.git_before)
        if clean and self.snapshot is not None:
            snap.discard(self.snapshot, dirs=self.dirs)
        elif clean:
            snap.empty_scratch(self.dirs)  # R17
        return ()


def prepare_laptop_attempt(root: str, *, run_id: str, attempt: int, court_home: str,
                           extra_roots: tuple[str, ...] = (), max_entries: int = 500_000) -> LaptopAttempt:
    """Refuse (sandbox_missing, then check_roots) before any folder exists; then git_warning, the git inventory,
    the snapshot and the spec."""
    if not os.path.isfile(SANDBOX_EXEC):
        raise RootRefused("sandbox_missing", SANDBOX_EXEC)
    top, extras = check_roots(root, tuple(extra_roots), home=real_home(), court_home=court_home,
                              gavel_paths=gavel_reads())
    roots = (top, *extras)
    warnings = tuple(f"{r}: {w}" for r in roots if (w := git_warning(r)))  # R18: every root
    host, os_version = host_fact(), os_fact()  # before any snapshot: a late failure strands no snap/<attempt>
    dirs = run_layout(court_home, run_id)
    git_before = os.path.join(dirs.run_dir, f"git-before-{attempt}.json")  # outside snap/, never in the sandbox
    # the profile writes only the roots, scratch, /dev/null and /dev/tty: scratch is its one writable non-root folder
    # before the attempt, with or without a snapshot (R10), persisted (R19)
    snap.save_git_inventory(snap.git_inventory(roots, writable=(dirs.scratch,)), git_before)
    taken = snap.take(roots, run_dir=dirs.run_dir, run_id=run_id, attempt=attempt, max_entries=max_entries)
    s = taken if isinstance(taken, snap.Snapshot) else None
    undo = "snapshot" if s else f"none:{taken.reason}"
    spec = target_spec("local", root=top, run_dir=dirs.run_dir, extra_roots=extras, host=host, os=os_version,
                       profile_hash=profile_hash(), undo=undo, snapshot=s.id if s else "")
    return LaptopAttempt(spec, s, undo, warnings, dirs, roots, git_before)

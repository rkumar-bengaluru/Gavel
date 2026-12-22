"""Per-attempt snapshot of the laptop target's write roots: take, restore, verify, discard (M3 A2).

Plus the controller-side git inventory (ruling R10), which reads files and never runs git (ruling R11).

Known limits: hard links come back as separate files (`cp -R` does not keep them); ACLs on files are not kept
by `cp -c -R -p` and are reported as differences at restore; sockets, FIFOs and devices are listed but not
restored. Symlinks are never followed: copied, compared and removed as links.
"""
from __future__ import annotations

import ctypes
import errno
import functools
import hashlib
import json
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from typing import Literal

from gavel.target.roots import inside

_CP = ("/bin/cp", "-c", "-R", "-p")
_XATTR_NOFOLLOW = 0x0001
_ACL_TYPE_EXTENDED = 0x00000100


@functools.cache
def _libc():
    """macOS libc, bound on first use (the module imports anywhere; only the laptop calls it)."""
    lib = ctypes.CDLL(None, use_errno=True)
    lib.acl_get_link_np.restype = ctypes.c_void_p
    lib.acl_get_link_np.argtypes = (ctypes.c_char_p, ctypes.c_int)
    lib.acl_free.argtypes = (ctypes.c_void_p,)
    lib.listxattr.restype = ctypes.c_ssize_t
    lib.listxattr.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int)
    return lib


class _Statfs(ctypes.Structure):  # <sys/mount.h>, 64-bit inode layout (the only one on arm64)
    _fields_ = [("f_bsize", ctypes.c_uint32), ("f_iosize", ctypes.c_int32), ("f_blocks", ctypes.c_uint64),
                ("f_bfree", ctypes.c_uint64), ("f_bavail", ctypes.c_uint64), ("f_files", ctypes.c_uint64),
                ("f_ffree", ctypes.c_uint64), ("f_fsid", ctypes.c_int32 * 2), ("f_owner", ctypes.c_uint32),
                ("f_type", ctypes.c_uint32), ("f_flags", ctypes.c_uint32), ("f_fssubtype", ctypes.c_uint32),
                ("f_fstypename", ctypes.c_char * 16), ("f_mntonname", ctypes.c_char * 1024),
                ("f_mntfromname", ctypes.c_char * 1024), ("f_flags_ext", ctypes.c_uint32),
                ("f_reserved", ctypes.c_uint32 * 7)]


def _statfs(path: bytes, buf) -> int:
    lib = _libc()
    return (getattr(lib, "statfs$INODE64", None) or lib.statfs)(path, buf)  # x86_64: the 64-bit layout is $INODE64


@dataclass(frozen=True)
class RunDirs:
    run_dir: str
    scratch: str
    snap: str


@dataclass(frozen=True)
class Snapshot:
    id: str
    snap_dir: str
    roots: tuple[str, ...]
    manifests: tuple[str, ...]


@dataclass(frozen=True)
class NoSnapshot:
    reason: Literal["too_large", "too_slow", "wrong_volume", "not_apfs", "clone_failed"]


@dataclass(frozen=True)
class RestoreResult:
    ok: bool
    differences: tuple[str, ...]
    not_restored: tuple[str, ...]


def _volume(path: str) -> tuple[str, int]:
    """(file system type name, device) of the volume holding path; the one helper tests replace."""
    s = _Statfs()
    if _statfs(os.fsencode(path), ctypes.byref(s)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), path)
    return s.f_fstypename.decode(), os.lstat(path).st_dev


def _xattrs(path: str) -> list[str]:
    p = os.fsencode(path)
    n = _libc().listxattr(p, None, 0, _XATTR_NOFOLLOW)
    buf = ctypes.create_string_buffer(max(n, 1))
    if n < 0 or _libc().listxattr(p, buf, n, _XATTR_NOFOLLOW) < 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), path)
    return sorted(x.decode() for x in buf.raw[:n].split(b"\0") if x)


def _has_acl(path: str) -> bool:
    """True when path has an ACL, or when it cannot be read (fail safe: reported at restore)."""
    ctypes.set_errno(0)
    acl = _libc().acl_get_link_np(os.fsencode(path), _ACL_TYPE_EXTENDED)
    if acl:
        _libc().acl_free(acl)
        return True
    return ctypes.get_errno() != errno.ENOENT  # ENOENT: no ACL


def _entry(path: str, rel: str) -> dict:
    st = os.lstat(path)
    t = ("d" if stat.S_ISDIR(st.st_mode) else "f" if stat.S_ISREG(st.st_mode)
         else "l" if stat.S_ISLNK(st.st_mode) else "o")
    e = {"path": rel, "type": t, "mode": stat.S_IMODE(st.st_mode), "size": st.st_size if t in "fl" else 0}
    if t == "l":
        e["link"] = os.readlink(path)
    if t == "f":
        e["mtime_ns"] = st.st_mtime_ns
    e["xattrs"], e["acl"] = _xattrs(path), _has_acl(path)
    return e


def manifest(root: str) -> list[dict]:
    """One entry per path under root ("." is the root itself), sorted; raises OSError on an unreadable folder."""
    out = [_entry(root, ".")]

    def walk(d: str, rel: str):
        with os.scandir(d) as it:
            for de in it:
                r = f"{rel}{de.name}"
                out.append(_entry(de.path, r))
                if de.is_dir(follow_symlinks=False):
                    walk(de.path, r + "/")

    walk(root, "")
    return sorted(out, key=lambda e: e["path"])


def _count(roots: tuple[str, ...], stop: int) -> int:
    n = 0
    stack = list(roots)
    while stack and n < stop:
        try:
            with os.scandir(stack.pop()) as it:
                for de in it:
                    n += 1
                    if de.is_dir(follow_symlinks=False):
                        stack.append(de.path)
        except OSError:
            pass  # the clone of an unreadable folder fails later as clone_failed
    return n


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _differences(want: list[dict], root: str, *, clone: str | None = None) -> list[str]:
    """Root-relative paths where the tree at root differs from its manifest; sockets etc. are skipped.

    With clone (at restore): ACLs are compared, and a regular file whose size or mtime differs passes when its
    SHA-256 equals the snapshot copy's.
    """
    try:
        got = {e["path"]: e for e in manifest(root)} if os.path.isdir(root) and not os.path.islink(root) else {}
    except OSError:
        return ["."]
    keys = ["type", "mode", "xattrs"] + (["acl"] if clone else [])
    bad = []
    for w in want:
        g = got.pop(w["path"], None)
        if w["type"] == "o":
            continue
        rel, full = w["path"], os.path.join(root, w["path"])
        if g is None or g["type"] != w["type"]:
            bad.append(rel)
        elif w["type"] == "l":
            if g["link"] != w["link"]:
                bad.append(rel)
        elif any(g[k] != w[k] for k in keys) or w["type"] == "f" and (g["size"], g["mtime_ns"]) != (w["size"], w["mtime_ns"]) and (
                not clone or _sha(full) != _sha(os.path.join(clone, rel))):
            bad.append(rel)
    bad += [p for p, g in got.items() if g["type"] != "o"]
    return bad


def _check_inside(path: str, base: str) -> str:
    """Refuse a path not strictly inside base, or reached through a symlinked folder below base."""
    path, base = os.path.normpath(path), os.path.normpath(base)
    if not path.startswith(base.rstrip("/") + "/"):
        raise ValueError(f"refusing to remove {path}: not inside {base}")
    p = os.path.dirname(path)
    while len(p) > len(base):
        if os.path.islink(p):
            raise ValueError(f"refusing to remove {path}: {p} is a symlink")
        p = os.path.dirname(p)
    return path


def _remove(path: str, base: str) -> None:
    """Remove path inside base; a symlink is unlinked, never followed; read-only folders are made writable."""
    path = _check_inside(path, base)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(path)
        return

    def writable(d: str):
        os.chmod(d, 0o700)  # d is a real folder: scandir below never yields a followed link
        with os.scandir(d) as it:
            for de in it:
                if de.is_dir(follow_symlinks=False):
                    writable(de.path)

    writable(path)
    shutil.rmtree(path)


def _clone(src: str, dst: str, timeout: float) -> bool:
    # "<src>/." into a fresh dst clones the root's own mode too
    return subprocess.run([*_CP, src.rstrip("/") + "/.", dst], capture_output=True, timeout=timeout,
                          check=False).returncode == 0


def take(roots: tuple[str, ...], *, run_dir: str, run_id: str, attempt: int, max_entries: int = 500_000,
         max_seconds: float = 60.0) -> Snapshot | NoSnapshot:
    """Clone each root (APFS clonefile) to <run_dir>/snap/<attempt>/<n> and verify it against its manifest.

    An existing snap_dir is never overwritten (FileExistsError): an interrupted run's snapshot stays. Any failure
    removes the partial clone.
    """
    snap_dir = os.path.join(run_dir, "snap", str(attempt))
    if os.path.lexists(snap_dir):
        raise FileExistsError(f"snapshot folder already exists: {snap_dir}")
    if _count(roots, max_entries + 1) > max_entries:
        return NoSnapshot("too_large")
    os.makedirs(os.path.dirname(snap_dir), mode=0o700, exist_ok=True)
    _, dev = _volume(run_dir)
    for r in roots:
        fs, rdev = _volume(r)
        if fs != "apfs":
            return NoSnapshot("not_apfs")
        if rdev != dev:
            return NoSnapshot("wrong_volume")
    os.mkdir(snap_dir, 0o700)
    deadline = time.monotonic() + max_seconds
    manifests = []
    reason = None
    try:
        for n, r in enumerate(roots):
            want = manifest(r)
            mpath = os.path.join(snap_dir, f"manifest-{n}.jsonl")
            with open(mpath, "w") as f:
                f.writelines(json.dumps(e, sort_keys=True) + "\n" for e in want)
            manifests.append(mpath)
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(_CP[0], max_seconds)
            clone = os.path.join(snap_dir, str(n))
            if not _clone(r, clone, left) or _differences(want, clone):
                reason = "clone_failed"
                break
    except subprocess.TimeoutExpired:
        reason = "too_slow"
    except OSError:
        reason = "clone_failed"
    except BaseException:
        _remove(snap_dir, run_dir)
        raise
    if reason:
        _remove(snap_dir, run_dir)
        return NoSnapshot(reason)
    return Snapshot(id=f"{run_id}/{attempt}", snap_dir=snap_dir, roots=tuple(roots), manifests=tuple(manifests))


def _read_manifest(path: str) -> list[dict]:
    with open(path) as f:
        return [json.loads(line) for line in f]


def restore(snap: Snapshot) -> RestoreResult:
    """Put every root back as it was at take. The caller must have stopped the tool server first (not checked).

    Each current root (folder, or a symlink left there: moved, never followed) goes aside to
    <parent>/.<name>.gavel-aside-<attempt> by os.rename; the clone is copied back and verified. All roots equal
    to their manifests: asides removed, ok. Any difference: nothing is deleted (root, aside, snapshot kept).
    Hard links come back as separate files; file ACLs are lost and reported as differences.
    """
    attempt = os.path.basename(snap.snap_dir)
    asides = [os.path.join(os.path.dirname(r), f".{os.path.basename(r)}.gavel-aside-{attempt}") for r in snap.roots]
    for a in asides:
        if os.path.lexists(a):
            raise FileExistsError(f"aside already exists: {a}")
    differences, not_restored = [], []
    for n, (root, aside) in enumerate(zip(snap.roots, asides)):
        want = _read_manifest(snap.manifests[n])
        clone = os.path.join(snap.snap_dir, str(n))
        not_restored += [os.path.normpath(os.path.join(root, e["path"])) for e in want if e["type"] == "o"]
        if os.path.lexists(root):
            os.rename(root, aside)
        try:
            copied = _clone(clone, root, timeout=3600)
        except subprocess.TimeoutExpired:
            copied = False
        if not copied:
            differences.append(root)
            continue
        bad = _differences(want, clone) + _differences(want, root, clone=clone)  # the copy must still match too
        differences += [os.path.normpath(os.path.join(root, p)) for p in bad]
    ok = not differences
    if ok:
        for root, aside in zip(snap.roots, asides):
            _remove(aside, os.path.dirname(root))
    return RestoreResult(ok=ok, differences=tuple(sorted(set(differences))), not_restored=tuple(sorted(not_restored)))


def discard(snap: Snapshot, *, dirs: RunDirs) -> None:
    """Remove the snapshot and empty scratch; refuses either path if not inside dirs.run_dir.

    A scratch that is a symlink is unlinked, never listed through; a real folder is renamed to
    <run_dir>/scratch.dead before removal, and scratch is re-created 0o700.
    """
    _check_inside(dirs.scratch, dirs.run_dir)
    _check_inside(snap.snap_dir, dirs.run_dir)
    _remove(snap.snap_dir, dirs.run_dir)
    empty_scratch(dirs)


def empty_scratch(dirs: RunDirs) -> None:
    """Empty scratch (refused if not inside dirs.run_dir): a symlink is unlinked, never listed through; a real folder
    is renamed to <run_dir>/scratch.dead before removal; scratch is re-created 0o700."""
    scratch = _check_inside(dirs.scratch, dirs.run_dir)
    try:
        st = os.lstat(scratch)
    except FileNotFoundError:
        st = None
    if st and stat.S_ISDIR(st.st_mode):
        dead = os.path.join(dirs.run_dir, "scratch.dead")
        _remove(dead, dirs.run_dir)
        os.rename(scratch, dead)
        _remove(dead, dirs.run_dir)
    elif st:
        os.unlink(scratch)
    os.mkdir(scratch, 0o700)
    os.chmod(scratch, 0o700)


# --- git inventory (ruling R10) ---

_GITDIR_FILES = ("config", "config.worktree", "commondir", "info/attributes")
_GITDIR_TREES = ("hooks", "modules", "worktrees")


@dataclass(frozen=True)
class GitInventory:
    entries: dict  # key (root-relative path, extra roots prefixed "<n>:") -> type, hash, "unreadable" or None


def _file_sha(base: str, rel: str) -> str | None:
    """SHA-256 of base/rel if it is a regular file reached without any symlink: None if absent,
    "l:<target>" for a symlink (on the file or a folder on the way), "o" for a FIFO, device or socket,
    "unreadable" on any error. Never opens anything but a regular file, never blocks."""
    p = base
    try:
        for part in rel.split("/"):
            p = os.path.join(p, part)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                return "l:" + os.readlink(p)
            if p != os.path.join(base, rel) and not stat.S_ISDIR(st.st_mode):
                return None  # git would not find the file under a non-folder
        if not stat.S_ISREG(st.st_mode):
            return "o"
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):  # swapped between lstat and open
                return "o"
            h = hashlib.sha256()
            for chunk in iter(lambda: os.read(fd, 1 << 20), b""):
                h.update(chunk)
            return h.hexdigest()
        finally:
            os.close(fd)
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"


def _tree_sha(top: str) -> str | None:
    """SHA-256 over sorted (relpath, type, mode, content sha or link) of a tree; objects/ is not entered."""
    if not os.path.lexists(top):
        return None
    rows = []

    def walk(d: str, rel: str):
        try:
            it = list(os.scandir(d))
        except OSError:
            rows.append((rel, "unreadable", 0, ""))
            return
        for de in it:
            r = rel + de.name
            try:
                st = de.stat(follow_symlinks=False)
            except OSError:
                rows.append((r, "unreadable", 0, ""))
                continue
            if stat.S_ISLNK(st.st_mode):
                rows.append((r, "l", st.st_mode, os.readlink(de.path)))
            elif stat.S_ISDIR(st.st_mode):
                rows.append((r, "d", st.st_mode, ""))
                if de.name != "objects":
                    walk(de.path, r + "/")
            elif stat.S_ISREG(st.st_mode):
                rows.append((r, "f", st.st_mode, _file_sha(d, de.name)))
            else:
                rows.append((r, "o", st.st_mode, ""))

    if os.path.islink(top) or not os.path.isdir(top):
        rows.append(("", "l:" + os.readlink(top) if os.path.islink(top) else "f", 0, ""))
    else:
        walk(top, "")
    return hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest()


def _gitdir(entries: dict, d: str, key: str) -> None:
    for f in _GITDIR_FILES:
        entries[f"{key}/{f}"] = _file_sha(d, f)
    for t in _GITDIR_TREES:
        entries[f"{key}/{t}"] = _tree_sha(os.path.join(d, t))


_SANDBOX_WRITABLE = ("/private/tmp",)  # what the profile lets the sandbox write besides the roots and scratch


def git_inventory(roots: tuple[str, ...], *, writable: tuple[str, ...] = ()) -> GitInventory:
    """Every `.git` (any case, depth, type), every folder holding a HEAD outside a .git, the hashes of each git
    folder's config files and hooks/modules/worktrees trees, and of every .gitattributes, plus every symlink into a
    place the sandbox can write that is not a root (`/private/tmp`, and `writable`: scratch). Reads files only:
    never runs git, never follows a symlink, never raises on an unreadable entry."""
    entries: dict = {}
    real_roots = [os.path.realpath(r) for r in roots]
    open_areas = [os.path.realpath(w) for w in (*_SANDBOX_WRITABLE, *writable)]
    for n, root in enumerate(roots):
        prefix = "" if n == 0 else f"{n}:"

        def key(rel: str, prefix: str = prefix) -> str:
            return prefix + (rel or ".")

        def walk(d: str, rel: str):
            try:
                it = list(os.scandir(d))
            except OSError:
                entries[key(rel.rstrip("/"))] = "unreadable"
                return
            head = False
            for de in it:
                r, cf = rel + de.name, de.name.casefold()
                try:
                    is_dir, is_link, is_file = (de.is_dir(follow_symlinks=False), de.is_symlink(),
                                                de.is_file(follow_symlinks=False))
                except OSError:
                    entries[key(r)] = "unreadable"
                    continue
                if is_link:  # R14/R20: owner git run through root/vendor -> a repo the model could have built
                    target = os.path.realpath(de.path)
                    if not any(inside(target, rr) for rr in real_roots) and any(inside(target, w) for w in open_areas):
                        entries[f"symlink-out:{key(r)} -> {target}"] = "l"
                if cf == ".git":
                    if is_link:
                        entries[key(r)] = "l:" + os.readlink(de.path)
                    elif is_dir:
                        entries[key(r)] = "d"
                        _gitdir(entries, de.path, key(r))
                    elif is_file:
                        entries[key(r)] = "f:" + str(_file_sha(d, de.name))
                    else:
                        entries[key(r)] = "o"
                    continue  # a .git is hashed, not walked
                if cf == "head":
                    head = True
                if cf == ".gitattributes" and not is_dir:
                    entries[key(r)] = _file_sha(d, de.name)
                if is_dir:
                    walk(de.path, r + "/")
            # git takes a folder holding HEAD for a repository (a bare one moved in); a project file named HEAD
            # is a false positive that fails safe (the attempt asks the owner)
            if head:
                entries[key(rel.rstrip("/"))] = "HEAD"
                _gitdir(entries, d, key(rel.rstrip("/")))

        walk(root, "")
    return GitInventory(entries=entries)


def save_git_inventory(inv: GitInventory, path: str) -> None:
    """Write inv as JSON, 0o600; an existing file is never overwritten (FileExistsError), as for a snapshot."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(inv.entries, f, sort_keys=True)


def load_git_inventory(path: str) -> GitInventory:
    with open(path) as f:
        entries = json.load(f)
    if not isinstance(entries, dict):
        raise TypeError(f"not a git inventory: {path}")
    return GitInventory(entries=entries)


def git_changes(before: GitInventory, after: GitInventory) -> tuple[str, ...]:
    """Sorted keys new, gone, of changed type or changed hash; () means no repository was planted or changed."""
    keys = before.entries.keys() | after.entries.keys()
    return tuple(sorted(k for k in keys if before.entries.get(k) != after.entries.get(k)))

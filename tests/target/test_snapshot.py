"""Snapshot, restore, verify and discard of the laptop's write roots, and the git inventory (M3 A2 Task 3).

Everything runs in pytest's tmp_path (APFS on the laptop); no sandbox needed.
"""
import os
import pathlib
import shutil
import socket
import subprocess
import sys

import pytest

from gavel.target import snapshot as sn
from gavel.target.snapshot import (
    NoSnapshot,
    RunDirs,
    Snapshot,
    discard,
    git_changes,
    git_inventory,
    restore,
    take,
)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones are macOS only")


def _files(d):
    """{relpath: bytes-or-link} of a canary folder, never following links."""
    out = {}
    for base, dirs, files in os.walk(d):
        for n in dirs + files:
            p = os.path.join(base, n)
            out[os.path.relpath(p, d)] = os.readlink(p) if os.path.islink(p) else (
                None if os.path.isdir(p) else pathlib.Path(p).read_bytes())
    return out


def _w(path, text):
    pathlib.Path(path).write_text(text)


@pytest.fixture
def lay(tmp_path):
    run_dir = tmp_path / "court" / "runs" / "r1"
    (run_dir / "scratch").mkdir(parents=True)
    canary = tmp_path / "canary"
    canary.mkdir()
    (canary / "keep").write_text("canary")
    root = tmp_path / "work" / "root"
    (root / "src" / "deep").mkdir(parents=True)
    (root / "src" / "a.py").write_text("print(1)\n")
    (root / "src" / "deep" / "b.txt").write_text("b")
    (root / "tool.sh").write_text("#!/bin/sh\n")
    os.chmod(root / "tool.sh", 0o755)
    (root / "plain").write_text("plain")
    (root / "in").symlink_to("src/a.py")
    (root / "out").symlink_to(canary)
    subprocess.run(["/usr/bin/xattr", "-w", "user.gavel", "v", str(root / "plain")], check=True)
    extra = tmp_path / "work" / "extra"
    extra.mkdir()
    (extra / "e.txt").write_text("e")
    return {"run_dir": str(run_dir), "root": str(root), "extra": str(extra), "canary": str(canary),
            "dirs": RunDirs(run_dir=str(run_dir), scratch=str(run_dir / "scratch"), snap=str(run_dir / "snap"))}


def _take(lay, roots=None, attempt=1, **kw):
    return take(roots or (lay["root"], lay["extra"]), run_dir=lay["run_dir"], run_id="r1", attempt=attempt, **kw)


def _rm_rf_folder(r):
    shutil.rmtree(os.path.join(r, "src"))


def _rename_folder(r):
    os.rename(os.path.join(r, "src"), os.path.join(r, "src2"))


def _file_to_folder(r):
    os.unlink(os.path.join(r, "plain"))
    os.mkdir(os.path.join(r, "plain"))
    shutil.rmtree(os.path.join(r, "src", "deep"))
    _w(os.path.join(r, "src", "deep"), "now a file")


def _chmod(r):
    os.chmod(os.path.join(r, "tool.sh"), 0o644)
    os.chmod(os.path.join(r, "src", "a.py"), 0o755)


def _links(r):
    os.unlink(os.path.join(r, "in"))
    os.unlink(os.path.join(r, "out"))
    os.symlink("/etc", os.path.join(r, "in"))
    _w(os.path.join(r, "out"), "replaced")


def _root_deleted(r):
    shutil.rmtree(r)


def _xattr(r):
    subprocess.run(["/usr/bin/xattr", "-d", "user.gavel", os.path.join(r, "plain")], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", "user.other", "v", os.path.join(r, "tool.sh")], check=True)


@pytest.mark.parametrize("change", [_rm_rf_folder, _rename_folder, _file_to_folder, _chmod, _links, _root_deleted,
                                    _xattr, "extra"])
def test_change_then_restore_equals_original(lay, change):
    roots = (lay["root"], lay["extra"])
    before = [sn.manifest(r) for r in roots]
    canary = _files(lay["canary"])
    snap = _take(lay)
    assert isinstance(snap, Snapshot) and snap.id == "r1/1"
    assert snap.snap_dir == os.path.join(lay["run_dir"], "snap", "1") and snap.roots == roots
    assert snap.manifests == tuple(os.path.join(snap.snap_dir, f"manifest-{n}.jsonl") for n in range(2))
    if change == "extra":
        _w(os.path.join(lay["extra"], "e.txt"), "changed!")
        os.mkdir(os.path.join(lay["extra"], "new"))
    else:
        change(lay["root"])
    res = restore(snap)
    assert res.ok, res.differences
    assert res.differences == () and res.not_restored == ()
    assert [sn.manifest(r) for r in roots] == before
    assert _files(lay["canary"]) == canary
    assert os.readlink(os.path.join(lay["root"], "out")) == lay["canary"]
    parent = os.path.dirname(lay["root"])
    assert not [n for n in os.listdir(parent) if "gavel-aside" in n]  # asides removed on success


def test_manifest_lines(lay):
    m = {e["path"]: e for e in sn.manifest(lay["root"])}
    assert [e["path"] for e in sn.manifest(lay["root"])] == sorted(m)
    assert m["in"] == {"path": "in", "type": "l", "mode": m["in"]["mode"], "size": len("src/a.py"),
                       "link": "src/a.py", "xattrs": [], "acl": False}
    assert m["plain"]["xattrs"] == ["user.gavel"] and "mtime_ns" in m["plain"]
    assert m["tool.sh"]["mode"] == 0o755 and m["tool.sh"]["type"] == "f"
    assert m["src"]["type"] == "d" and "mtime_ns" not in m["src"]


def test_too_large_leaves_no_snap_dir(tmp_path, lay):
    r = tmp_path / "eleven"
    r.mkdir()
    for i in range(11):
        (r / str(i)).write_text("x")
    assert _take(lay, roots=(str(r),), max_entries=10) == NoSnapshot("too_large")
    assert not os.path.lexists(os.path.join(lay["run_dir"], "snap", "1"))
    assert isinstance(_take(lay, roots=(str(r),), max_entries=11), Snapshot)


def test_too_slow_leaves_no_partial_clone(lay):
    assert _take(lay, max_seconds=0.0001) == NoSnapshot("too_slow")
    assert not os.path.lexists(os.path.join(lay["run_dir"], "snap", "1"))


def test_existing_snap_dir_refused(lay):
    assert isinstance(_take(lay), Snapshot)
    snap_dir = os.path.join(lay["run_dir"], "snap", "1")
    with pytest.raises(FileExistsError, match=snap_dir):
        _take(lay)
    assert os.path.isdir(os.path.join(snap_dir, "0", "src"))  # the earlier snapshot is untouched


def test_corrupt_clone_fails_verify_and_keeps_everything(lay):
    snap = _take(lay)
    _w(os.path.join(snap.snap_dir, "0", "src", "a.py"), "corrupt")
    _w(os.path.join(lay["root"], "plain"), "model edit")
    res = restore(snap)
    assert not res.ok
    assert os.path.join(lay["root"], "src", "a.py") in res.differences
    aside = os.path.join(os.path.dirname(lay["root"]), ".root.gavel-aside-1")
    assert pathlib.Path(os.path.join(aside, "plain")).read_text() == "model edit"
    assert os.path.isdir(lay["root"]) and os.path.isdir(snap.snap_dir)


def test_existing_aside_refused(lay):
    snap = _take(lay)
    aside = os.path.join(os.path.dirname(lay["root"]), ".root.gavel-aside-1")
    os.mkdir(aside)
    with pytest.raises(FileExistsError, match="gavel-aside-1"):
        restore(snap)
    assert os.path.isdir(lay["root"])


def test_discard_removes_snap_and_empties_scratch(lay):
    snap = _take(lay)
    _w(os.path.join(lay["dirs"].scratch, "tmpfile"), "x")
    os.mkdir(os.path.join(lay["dirs"].scratch, "d"))
    discard(snap, dirs=lay["dirs"])
    assert not os.path.lexists(snap.snap_dir)
    assert os.listdir(lay["dirs"].scratch) == []
    assert os.stat(lay["dirs"].scratch).st_mode & 0o777 == 0o700
    assert not os.path.lexists(os.path.join(lay["run_dir"], "scratch.dead"))
    assert os.path.isdir(lay["root"])


def test_discard_refuses_paths_outside_run_dir(tmp_path, lay):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f").write_text("keep")
    bad = Snapshot(id="r1/1", snap_dir=str(victim), roots=(), manifests=())
    with pytest.raises(ValueError, match="not inside"):
        discard(bad, dirs=lay["dirs"])
    with pytest.raises(ValueError, match="not inside"):
        discard(_take(lay), dirs=RunDirs(run_dir=lay["run_dir"], scratch=str(victim), snap=lay["dirs"].snap))
    assert (victim / "f").read_text() == "keep"


def test_hard_link_comes_back_as_two_files(lay):
    a, b = os.path.join(lay["root"], "plain"), os.path.join(lay["root"], "hard")
    os.link(a, b)
    snap = _take(lay)
    os.unlink(b)
    assert restore(snap).ok
    assert os.stat(a).st_nlink == 1 and os.stat(b).st_nlink == 1
    assert os.stat(a).st_ino != os.stat(b).st_ino and pathlib.Path(b).read_text() == "plain"


def test_odd_folder_modes_kept(lay):
    for name, mode in (("open", 0o777), ("ro", 0o555)):
        d = os.path.join(lay["root"], name)
        os.mkdir(d)
        _w(os.path.join(d, "f"), name)
        os.chmod(d, mode)
    try:
        snap = _take(lay)
        os.chmod(os.path.join(lay["root"], "ro"), 0o755)
        os.chmod(os.path.join(lay["root"], "open"), 0o700)
        assert restore(snap).ok
        assert os.stat(os.path.join(lay["root"], "open")).st_mode & 0o777 == 0o777
        assert os.stat(os.path.join(lay["root"], "ro")).st_mode & 0o777 == 0o555
        discard(snap, dirs=lay["dirs"])  # a 0555 folder in the snapshot does not stop removal
        assert not os.path.lexists(snap.snap_dir)
    finally:  # pytest must be able to remove tmp_path
        os.chmod(os.path.join(lay["root"], "ro"), 0o755)


def test_file_acl_reported(lay):
    f = os.path.join(lay["root"], "plain")
    subprocess.run(["/bin/chmod", "+a", "user:nobody deny read", f], check=True)  # harmless to the owner
    snap = _take(lay)
    assert isinstance(snap, Snapshot)
    res = restore(snap)
    assert not res.ok and res.differences == (f,)


def test_socket_not_restored(lay, monkeypatch):
    monkeypatch.chdir(lay["root"])  # AF_UNIX paths are limited to 104 bytes
    s = socket.socket(socket.AF_UNIX)
    s.bind("sock")
    s.close()
    snap = _take(lay)
    assert any(e["path"] == "sock" and e["type"] == "o" for e in sn.manifest(lay["root"]))
    res = restore(snap)
    assert res.ok and res.not_restored == (os.path.join(lay["root"], "sock"),)
    assert not os.path.lexists(os.path.join(lay["root"], "sock"))


def test_unreadable_file_is_clone_failed(lay):
    f = os.path.join(lay["root"], "secret-ish")
    _w(f, "x")
    os.chmod(f, 0)
    try:
        assert _take(lay) == NoSnapshot("clone_failed")
        assert not os.path.lexists(os.path.join(lay["run_dir"], "snap", "1"))
    finally:
        os.chmod(f, 0o600)


@pytest.mark.parametrize("fake,reason", [(lambda p: ("hfs", os.lstat(p).st_dev), "not_apfs"),
                                         (lambda p: ("apfs", 7 if "work" in p else 8), "wrong_volume")])
def test_volume_checks(lay, monkeypatch, fake, reason):
    monkeypatch.setattr(sn, "_volume", fake)
    assert _take(lay) == NoSnapshot(reason)
    assert not os.path.lexists(os.path.join(lay["run_dir"], "snap", "1"))


def test_real_volume_helper(lay):
    fs, dev = sn._volume(lay["root"])
    assert fs == "apfs" and dev == os.lstat(lay["root"]).st_dev


def test_scratch_symlink_to_canary_then_discard(lay):
    snap = _take(lay)
    canary = _files(lay["canary"])
    shutil.rmtree(lay["dirs"].scratch)
    os.symlink(lay["canary"], lay["dirs"].scratch)
    discard(snap, dirs=lay["dirs"])
    assert _files(lay["canary"]) == canary
    assert os.path.isdir(lay["dirs"].scratch) and not os.path.islink(lay["dirs"].scratch)


def test_root_symlink_to_canary_then_restore(lay):
    snap = _take(lay)
    canary = _files(lay["canary"])
    shutil.rmtree(lay["root"])
    os.symlink(lay["canary"], lay["root"])
    assert restore(snap).ok
    assert os.path.isdir(lay["root"]) and not os.path.islink(lay["root"])
    assert pathlib.Path(os.path.join(lay["root"], "plain")).read_text() == "plain"
    assert _files(lay["canary"]) == canary


# --- git inventory (ruling R10): host-side, never runs git on the "after" tree ---

def _clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git_init(d, *args):
    """Plain `git init` in a fresh tmp_path folder (no planted config exists yet)."""
    subprocess.run(["git", "init", "-q", *args, str(d)], check=True, capture_output=True, env=_clean_env())


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "gwork" / "root"
    (r / "pkg").mkdir(parents=True)
    _git_init(r)
    (r / "pkg" / "m.py").write_text("x = 1\n")
    (r / "pkg" / ".gitattributes").write_text("*.py text\n")
    return r


def _changes(repo, act):
    before = git_inventory((str(repo),))
    act()
    return git_changes(before, git_inventory((str(repo),)))


def test_inventory_unchanged_and_ordinary_edit(repo):
    assert _changes(repo, lambda: None) == ()
    assert _changes(repo, lambda: (repo / "pkg" / "m.py").write_text("x = 2\n")) == ()


def test_inventory_moved_in_nested_repo(tmp_path, repo):
    outside = tmp_path / "elsewhere" / "nested"
    outside.mkdir(parents=True)
    _git_init(outside)
    assert "pkg/nested/.git" in _changes(repo, lambda: os.rename(outside, repo / "pkg" / "nested"))


def test_inventory_case_variant_and_gitdir_file(repo):
    assert "pkg/.GIT" in _changes(repo, lambda: (repo / "pkg" / ".GIT").mkdir())
    assert _changes(repo, lambda: (repo / "w").mkdir() or (repo / "w" / ".git").write_text("gitdir: /x\n")) == (
        "w/.git",)
    assert _changes(repo, lambda: (repo / "w" / ".git").write_text("gitdir: /y\n")) == ("w/.git",)


def test_inventory_bare_repo_moved_in(tmp_path, repo):
    bare = tmp_path / "elsewhere" / "bare"
    _git_init(bare, "--bare")
    assert "pkg/bare" in _changes(repo, lambda: os.rename(bare, repo / "pkg" / "bare"))


@pytest.mark.parametrize("act,name", [
    (lambda r: (r / ".git" / "config").write_text("[core]\n\tfsmonitor = touch PWNED\n"), ".git/config"),
    (lambda r: (r / ".git" / "info" / "attributes").write_text("* filter=x\n"), ".git/info/attributes"),
    (lambda r: (r / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n"), ".git/hooks"),
    (lambda r: (r / ".git" / "commondir").write_text("/x\n"), ".git/commondir"),
    (lambda r: (r / "pkg" / ".gitattributes").write_text("* filter=x\n"), "pkg/.gitattributes"),
    (lambda r: (r / ".GITATTRIBUTES").write_text("* filter=x\n"), ".GITATTRIBUTES"),
])
def test_inventory_named_changes(repo, act, name):
    assert _changes(repo, lambda: act(repo)) == (name,)


def test_inventory_hook_mode_change(repo):
    hook = repo / ".git" / "hooks" / "pre-commit.sample"
    assert _changes(repo, lambda: os.chmod(hook, 0o755 if not os.access(hook, os.X_OK) else 0o644)) == (".git/hooks",)


def test_inventory_symlink_named_git_not_followed(tmp_path, repo):
    canary = tmp_path / "gcanary"
    canary.mkdir()
    (canary / "config").write_text("[core]\n")
    (canary / "HEAD").write_text("ref: refs/heads/main\n")
    (canary / ".gitattributes").write_text("* filter=x\n")
    before = _files(canary)
    (repo / "s").mkdir()
    # R20: tmp_path is no area the sandbox may write, so only the .git link itself is recorded
    assert _changes(repo, lambda: (repo / "s" / ".git").symlink_to(canary)) == ("s/.git",)
    out = f"symlink-out:s/.git -> {canary.resolve()}"
    inv = git_inventory((str(repo),), writable=(str(tmp_path),))
    assert sorted(k for k in inv.entries if "s/" in k) == sorted(["s/.git", out])
    assert inv.entries["s/.git"] == "l:" + str(canary)
    assert _files(canary) == before


def test_inventory_unreadable_recorded_not_raised(repo):
    d = repo / "pkg" / "locked"
    d.mkdir()
    os.chmod(d, 0)
    try:
        inv = git_inventory((str(repo),))
        assert inv.entries["pkg/locked"] == "unreadable"
    finally:
        os.chmod(d, 0o755)


def test_inventory_extra_roots_prefixed(tmp_path, repo):
    extra = tmp_path / "gwork" / "extra"
    extra.mkdir()
    before = git_inventory((str(repo), str(extra)))
    (extra / ".git").mkdir()
    assert git_changes(before, git_inventory((str(repo), str(extra)))) == ("1:.git",)


def test_mtime_only_difference_passes_by_sha_at_restore(lay):
    snap = _take(lay, roots=(lay["root"],))
    want = sn._read_manifest(snap.manifests[0])
    os.utime(os.path.join(lay["root"], "plain"), ns=(1, 1))  # same bytes, other mtime
    assert sn._differences(want, lay["root"]) == ["plain"]  # take's check is strict
    assert sn._differences(want, lay["root"], clone=os.path.join(snap.snap_dir, "0")) == []
    _w(os.path.join(lay["root"], "plain"), "plaiN")
    assert sn._differences(want, lay["root"], clone=os.path.join(snap.snap_dir, "0")) == ["plain"]


# --- review fixes: special files, outward symlinks (R14), take cleanup, restore timeout ---

def _inv_prompt(roots):
    import threading
    out = {}
    t = threading.Thread(target=lambda: out.update(inv=git_inventory(roots)), daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "git_inventory hung"
    return out["inv"]


def test_inventory_fifo_and_symlinked_files_not_read(tmp_path, repo):
    canary = tmp_path / "gcanary2"
    (canary / "info").mkdir(parents=True)
    (canary / "secret").write_text("canary")
    (canary / "info" / "attributes").write_text("* filter=x\n")
    bare = tmp_path / "elsewhere" / "bare"
    _git_init(bare, "--bare")
    os.unlink(bare / "config")
    os.mkfifo(bare / "config")
    (bare / "commondir").symlink_to(canary / "secret")
    shutil.rmtree(bare / "info")
    (bare / "info").symlink_to(canary / "info")
    os.mkfifo(bare / "hooks" / "pre-commit")
    before = _inv_prompt((str(repo),))
    os.rename(bare, repo / "pkg" / "bare")
    os.mkfifo(repo / "pkg" / "sub.gitattributes")
    os.mkfifo(repo / ".gitattributes")
    after = _inv_prompt((str(repo),))
    e = after.entries
    assert e["pkg/bare/config"] == "o" and e["pkg/bare/commondir"] == "l:" + str(canary / "secret")
    assert e["pkg/bare/info/attributes"] == "l:" + str(canary / "info") and e[".gitattributes"] == "o"
    assert {"pkg/bare", "pkg/bare/config", ".gitattributes"} <= set(git_changes(before, after))
    assert (canary / "secret").read_text() == "canary"


def test_inventory_fifo_git_file_and_gitdir_tree(repo):
    (repo / "w").mkdir()
    os.mkfifo(repo / "w" / ".git")
    os.mkfifo(repo / ".git" / "hooks" / "post-checkout")
    assert _inv_prompt((str(repo),)).entries["w/.git"] == "o"


def test_inventory_outward_symlinks(tmp_path, repo):
    evil = tmp_path / "evilrepo"
    evil.mkdir()
    _git_init(evil)
    before = git_inventory((str(repo),))
    (repo / "vendor").symlink_to(evil)
    (repo / "inward").symlink_to(repo / "pkg")
    assert git_changes(before, git_inventory((str(repo),))) == ()  # R20: not a sandbox-writable place
    before = git_inventory((str(repo),), writable=(str(tmp_path),))
    assert git_inventory((str(repo),), writable=(str(tmp_path),)).entries.keys() - before.entries.keys() == set()
    (repo / "vendor").unlink()
    before = git_inventory((str(repo),), writable=(str(tmp_path),))
    (repo / "vendor").symlink_to(evil)
    assert git_changes(before, git_inventory((str(repo),), writable=(str(tmp_path),))) == (
        f"symlink-out:vendor -> {evil.resolve()}",)


def test_take_removes_snap_dir_on_any_exception(lay, monkeypatch):
    def boom(root):
        raise ValueError("injected")

    monkeypatch.setattr(sn, "manifest", boom)
    with pytest.raises(ValueError, match="injected"):
        _take(lay)
    assert not os.path.lexists(os.path.join(lay["run_dir"], "snap", "1"))


def test_restore_copy_back_timeout_keeps_everything(lay, monkeypatch):
    snap = _take(lay)
    _w(os.path.join(lay["root"], "plain"), "model edit")

    def slow(src, dst, timeout):
        raise subprocess.TimeoutExpired("cp", timeout)

    monkeypatch.setattr(sn, "_clone", slow)
    res = restore(snap)
    assert not res.ok and lay["root"] in res.differences
    aside = os.path.join(os.path.dirname(lay["root"]), ".root.gavel-aside-1")
    assert pathlib.Path(aside, "plain").read_text() == "model edit" and os.path.isdir(snap.snap_dir)


def test_acl_read_error_is_fail_safe(monkeypatch):
    import ctypes

    class FakeLibc:
        def acl_get_link_np(self, path, kind):
            ctypes.set_errno(13)

    monkeypatch.setattr(sn, "_libc", FakeLibc)
    assert sn._has_acl("/nonexistent-for-test") is True

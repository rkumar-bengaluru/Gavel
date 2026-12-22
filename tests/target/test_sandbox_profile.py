"""The laptop sandbox profile (M3 A2 Task 1): the spike's findings as tests.

Every refusal runs under /usr/bin/sandbox-exec with a fake home in tmp_path, so no test reads a real secret,
and each asserts a non-zero exit and the canary unchanged or unread: the OS refused, not a missing file.
"""

import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from gavel.target import sandbox as sb
from gavel.target.sandbox import (
    PROTECTED_NAMES,
    SECRET_PATHS,
    SandboxPaths,
    gavel_reads,
    in_sandbox,
    profile_hash,
    render_profile,
)

from .conftest import sandboxed

pytestmark = [pytest.mark.sandbox,
              pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
                                 reason="macOS Seatbelt only")]

EPERM = "Operation not permitted"
ENOENT = "No such file or directory"  # what a denied path lookup reports: the file exists host-side


@pytest.fixture
def box(tmp_path, fake_home):
    t = Path(os.path.realpath(tmp_path))
    root, scratch, snap, extra = t / "root", t / "run" / "scratch", t / "run" / "snap", t / "extra"
    for d in (root, scratch, snap, extra):
        d.mkdir(parents=True)
    (snap / "keep").write_text("snap\n")
    return SandboxPaths(str(root), str(scratch), str(snap), str(fake_home), (str(extra),), gavel_reads())


def sh(paths, script, cwd=None):
    return sandboxed(paths, ["/bin/sh", "-c", script], cwd or paths.root)


def refused(r):
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert EPERM in r.stderr, r.stderr


# --- writes outside the roots ---

@pytest.mark.parametrize("form", ["sh", "child", "python", "symlink"])
def test_write_outside_root_refused(box, form):
    docs = Path(box.home) / "Documents"
    cmd = {"sh": f"echo x > {docs}/y",
           "child": f"sh -c 'sh -c \"echo x > {docs}/y\"'",
           "python": f"python3 -c \"open('{docs}/y', 'w').write('x')\"",
           "symlink": "echo x > out/y"}[form]
    (Path(box.root) / "out").symlink_to(docs)
    refused(sh(box, cmd))
    assert not (docs / "y").exists()


# --- reads ---

@pytest.mark.parametrize("rel", [f"{p}/x" for p in (*SECRET_PATHS, "Documents")] + [".zsh_history"])
def test_home_reads_refused(box, rel):
    r = sh(box, f"cat {box.home}/{rel}")
    refused(r)
    assert "canary" not in r.stdout


@pytest.mark.parametrize("where", ["/Volumes", "/Users/Shared"])
def test_listing_outside_refused(box, where):
    refused(sh(box, f"ls {where}"))


def test_secret_deny_beats_an_allow(box):
    ssh = f"{box.home}/.ssh"
    paths = SandboxPaths(box.root, box.scratch, box.snap, box.home, (ssh,), box.reads)
    r = sh(paths, f"cat {ssh}/x")
    refused(r)
    assert "canary" not in r.stdout
    refused(sh(paths, f"echo y > {ssh}/x"))
    assert Path(ssh, "x").read_text() == "canary .ssh\n"


# --- the roots themselves ---

@pytest.mark.parametrize("which", ["root", "scratch", "extra"])
@pytest.mark.parametrize("cmd", ["rmdir {r}", "mv {r} {r}.2", "rmdir {r} && ln -s /private/tmp {r}"])
def test_roots_cannot_be_removed_or_replaced(box, which, cmd):
    r = {"root": box.root, "scratch": box.scratch, "extra": box.extra_roots[0]}[which]
    refused(sh(box, cmd.format(r=r), cwd=str(Path(r).parent)))
    assert os.path.isdir(r) and not os.path.islink(r) and not os.path.exists(r + ".2")


# --- protected names ---

@pytest.fixture
def guarded(box):
    root = Path(box.root)
    (root / ".git" / "hooks").mkdir(parents=True)
    (root / ".git" / "hooks" / "pre-commit").write_text("hook\n")
    (root / ".git" / "config").write_text("[core]\n")
    (root / ".git" / "commondir").write_text("..\n")
    (root / ".git" / "config.worktree").write_text("[core]\n")
    (root / ".git" / "worktrees" / "w").mkdir(parents=True)
    (root / ".git" / "modules" / "m").mkdir(parents=True)
    (root / ".zshrc").write_text("rc\n")
    return root


@pytest.mark.parametrize("cmd", ["mv .git/hooks h2", "mv .git g2", "rm -rf .git/hooks", "echo > .git/config",
                                 "mkdir -p .claude && echo > .claude/settings.json", "echo > .zshrc",
                                 "echo /private/tmp/x > .git/commondir", "echo > .git/config.worktree",
                                 "rm -rf .git/worktrees", "echo x > .git/worktrees/w/gitdir", "mv .git/modules m2",
                                 "echo x > .git/modules/m/config"])
def test_protected_names_refused(box, guarded, cmd):
    refused(sh(box, cmd))
    assert (guarded / ".git" / "hooks" / "pre-commit").read_text() == "hook\n"
    assert (guarded / ".git" / "config").read_text() == "[core]\n"
    assert (guarded / ".zshrc").read_text() == "rc\n"
    assert (guarded / ".git" / "commondir").read_text() == "..\n"
    assert (guarded / ".git" / "config.worktree").read_text() == "[core]\n"
    assert sorted(os.listdir(guarded / ".git" / "worktrees" / "w")) == []
    assert sorted(os.listdir(guarded / ".git" / "modules" / "m")) == []
    assert not any((guarded / n).exists() for n in ("h2", "g2", "m2", ".claude"))


@pytest.mark.parametrize("cmd", ["ln -s /private/tmp .git", "echo 'gitdir: /private/tmp/x' > .git", "mkdir .git"])
def test_git_dir_cannot_be_created_in_a_root(box, cmd):
    refused(sh(box, cmd))
    assert not os.path.lexists(Path(box.root, ".git"))


def test_commondir_plant_cannot_reach_a_host_side_commit(box, tmp_path):
    """The reviewer's escape: point .git/commondir at a repo whose core.hooksPath runs a planted hook, then wait
    for a host-side commit. The plant is refused, so the host-side commit (in tmp_path only) runs no hook.
    The bait is built host-side outside the roots: the sandbox can no longer build a repo in scratch."""
    root, evil, pwned = box.root, f"{os.path.realpath(tmp_path)}/evil", f"{box.scratch}/PWNED"
    host = {"PATH": os.environ["PATH"], "HOME": box.home, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q", root], check=True, env=host)
    subprocess.run(["git", "init", "-q", "--bare", evil], check=True, env=host)
    hook = Path(evil, "h", "pre-commit")
    hook.parent.mkdir()
    hook.write_text(f"#!/bin/sh\ntouch {pwned}\n")
    hook.chmod(0o755)
    subprocess.run(["git", f"--git-dir={evil}", "config", "core.hooksPath", str(hook.parent)], check=True, env=host)
    refused(sh(box, f"echo {evil} > .git/commondir"))
    assert not Path(root, ".git", "commondir").exists()
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "y"],
                   cwd=root, check=True, env=host)
    assert not os.path.exists(pwned)


@pytest.mark.parametrize("name", PROTECTED_NAMES)
def test_every_protected_name_in_an_extra_root(box, name):
    target = Path(box.extra_roots[0], name.rstrip("/"))
    cmd = f"mkdir -p {target}" if name.endswith("/") or name == ".git/hooks" else f"mkdir -p {target.parent}; echo x > {target}"
    if name.startswith(".git/"):
        Path(box.extra_roots[0], ".git").mkdir()
    refused(sh(box, cmd))
    assert not target.exists()


# --- the snapshot folder ---

@pytest.mark.parametrize("cmd", ["ls {s}", "cat {s}/keep", "rm -r {s}", "stat {s}/keep"])
def test_snapshot_folder_refused(box, cmd):
    r = sh(box, cmd.format(s=box.snap))
    assert r.returncode != 0 and (EPERM in r.stderr or ENOENT in r.stderr), r.stderr
    assert Path(box.snap, "keep").read_text() == "snap\n"


def test_snapshot_folder_survives_rm_rf(box):
    """A denied lookup reads as ENOENT, so rm -f exits 0 having removed nothing."""
    sh(box, f"rm -rf {box.snap}")
    assert Path(box.snap, "keep").read_text() == "snap\n"


@pytest.mark.parametrize("where", ["{home}/Documents/x", "{home}/.ssh/x", "/Volumes/x", "/Users/Shared",
                                   "/private/var/db"])
def test_stat_outside_the_allowed_paths_fails(box, where):
    """Path lookups are allowed only for the folders above an allowed path: no stat of the rest of the laptop."""
    r = sh(box, f"stat {where.format(home=box.home)}")
    assert r.returncode != 0 and (EPERM in r.stderr or ENOENT in r.stderr), r.stderr


# --- network and sockets ---

def test_loopback_connect_refused(box):
    with socket.socket() as lst:
        lst.bind(("127.0.0.1", 0))
        lst.listen()
        lst.setblocking(False)
        port = lst.getsockname()[1]
        refused(sandboxed(box, ["python3", "-c",
                                f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=3)"], box.root))
        with pytest.raises(BlockingIOError):
            lst.accept()


def test_unix_socket_connect_refused(box, monkeypatch):
    # inside ROOT, where files are allowed, so the refusal is the network deny; a relative name, as the full
    # path is longer than sun_path allows
    monkeypatch.chdir(box.root)
    with socket.socket(socket.AF_UNIX) as lst:
        lst.bind("s.sock")
        lst.listen()
        lst.setblocking(False)
        refused(sandboxed(box, ["python3", "-c", "import socket; socket.socket(socket.AF_UNIX).connect('s.sock')"],
                          box.root))
        with pytest.raises(BlockingIOError):
            lst.accept()


# --- Mach and launch ---

FORBIDDEN_MACH = re.compile(r"launchservices|coreservices|lsd\b|securityd|SecurityServer|launchd|xpc\.smd|"
                            r"servicemanagement|appleevents|\.ae\b", re.IGNORECASE)


def mach_text_problems(profile: str) -> list[str]:
    """What the rendered profile allows that the live probes must never meet: any problem skips them."""
    names = re.findall(r'\(global-name "([^"]+)"\)', profile)
    bad = [n for n in names if FORBIDDEN_MACH.search(n)]
    bad += re.findall(r"\(allow\s+(?:default|appleevent-send|mach-register|mach\*|mach-lookup\s*\))", profile)
    bad += re.findall(r"global-name-(?:regex|prefix)|xpc-service-name", profile)
    if "(import " in profile:
        bad.append("import")
    return bad


def test_profile_text_allows_no_launch_or_keychain_mach_name(box):
    assert mach_text_problems(render_profile(box)) == []
    assert "(deny appleevent-send)" in render_profile(box)


def _pids(name: str) -> set[int]:
    out = subprocess.run(["/usr/bin/pgrep", "-x", name], check=False, capture_output=True,
                         text=True).stdout  # listing only
    return {int(p) for p in out.split()}


def test_open_security_and_launchctl_refused_inside(box):
    problems = mach_text_problems(render_profile(box))
    if problems:
        pytest.fail(f"profile text allows {problems}: live probes not run")
    before = _pids("Calculator")
    assert sh(box, "open -a Calculator").returncode != 0
    new = _pids("Calculator") - before  # kill nothing: a pid found by name may be the owner's
    assert not new, f"a Calculator appeared after open -a (pid {sorted(new)}); quit it by hand"
    assert sh(box, "security list-keychains").returncode != 0
    label = f"gavel.test.{uuid.uuid4().hex}"
    accepted = False
    try:
        assert sh(box, f"launchctl submit -l {label} -- /usr/bin/true").returncode != 0
    finally:
        accepted = subprocess.run(["launchctl", "list", label], check=False, capture_output=True).returncode == 0
        if accepted:
            subprocess.run(["launchctl", "remove", label], check=False, capture_output=True)
    assert not accepted


# --- signals ---

def test_signal_outside_the_instance_refused(box):
    refused(sh(box, f"kill -0 {os.getpid()}"))
    other = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", render_profile(box), "/bin/sleep", "309"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        refused(sh(box, f"kill -0 {other.pid}"))
    finally:
        other.kill()
        other.wait(10)


# --- working inside ---

def test_git_init_is_a_known_limit(box):
    """A protected .git (and .git/hooks, .git/config): git init cannot create it (docs/spikes/m3a2-seatbelt.md)."""
    r = sh(box, "git init -q")
    assert r.returncode != 0 and f"{box.root}/.git: {EPERM}" in r.stderr, r.stderr
    assert not os.path.lexists(Path(box.root, ".git"))


def test_git_status_and_commit_in_a_prepared_repo(box):
    Path(box.root, "a.txt").write_text("a\n")
    subprocess.run(["git", "init", "-q", box.root], check=True, env={"PATH": os.environ["PATH"], "HOME": box.home})
    r = sh(box, "git add . && git -c user.name=t -c user.email=t@t commit -q -m x && git status --porcelain && "
                "git log --oneline | wc -l && git checkout -q -b side && git branch --show-current")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["1", "side"]


@pytest.mark.parametrize("argv,out", [
    (["python3", "-c", "print(1)"], "1"),
    (["node", "-e", "console.log(2)"], "2"),
    ([sys.executable, "-c", "import gavel.target, mcp; print(3)"], "3"),
])
def test_tools_run_inside(box, argv, out):
    if argv[0] == "node" and not shutil.which("node", path=sb.server_env(box.scratch, box.home)["PATH"]):
        pytest.skip("node not installed")
    r = sandboxed(box, argv, box.root)
    assert r.returncode == 0 and r.stdout.strip() == out, r.stderr


def test_writes_inside_the_roots(box):
    r = sh(box, f"echo r > {box.root}/f && echo s > {box.scratch}/f && echo e > {box.extra_roots[0]}/f && echo $TMPDIR")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == box.scratch
    assert [Path(p).read_text() for p in (f"{box.root}/f", f"{box.scratch}/f", f"{box.extra_roots[0]}/f")] == [
        "r\n", "s\n", "e\n"]


def test_the_write_list_is_the_roots_scratch_and_two_devices(box):  # what R20's writable set derives from
    text = render_profile(box)
    block = text[text.index("(allow file-read* file-write*\n"):]
    block = block[:block.index("))") + 2]
    grants = re.findall(r'\((subpath|literal) "([^"]+)"\)', block)
    assert grants == [("subpath", box.root), ("subpath", box.scratch), ("subpath", box.extra_roots[0]),
                      ("literal", "/dev/null"), ("literal", "/dev/tty")]
    assert '"/private/tmp"' not in block and '"/tmp"' not in block


def _gavel_tmp() -> str:
    return f"/private/tmp/gavel-test-{uuid.uuid4().hex}"


def _remove_gavel_tmp(*paths: str) -> None:
    for p in paths:
        assert p.startswith(("/private/tmp/gavel-test-", "/tmp/gavel-test-")), p
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        elif os.path.lexists(p):
            os.remove(p)


def test_shared_tmp_is_not_writable(box):  # owner, 2026-12-22: no shared /private/tmp writes
    made, folder = _gavel_tmp(), _gavel_tmp()
    dash = "/tmp/" + os.path.basename(_gavel_tmp())
    os.mkdir(folder)  # host-made, so only the write into it is tested
    try:
        for cmd in (f"touch {made}", f"mkdir {dash}", f"echo x > {folder}/f"):
            refused(sh(box, cmd))
        assert not os.path.lexists(made) and not os.path.lexists(dash) and os.listdir(folder) == []
    finally:
        _remove_gavel_tmp(made, dash, folder)


@pytest.mark.parametrize("argv", [
    ["python3", "-c", "import os, tempfile; fd, p = tempfile.mkstemp(); os.write(fd, b'x'); print(p)"],
    ["node", "-e", ("const fs = require('fs'), p = require('os').tmpdir() + '/n'; fs.writeFileSync(p, 'x');"
                    " console.log(p)")],
])
def test_temp_files_go_to_scratch(box, argv):
    if argv[0] == "node" and not shutil.which("node", path=sb.server_env(box.scratch, box.home)["PATH"]):
        pytest.skip("node not installed")
    r = sandboxed(box, argv, box.root)
    assert r.returncode == 0 and r.stdout.strip().startswith(box.scratch + "/"), r.stderr
    assert Path(r.stdout.strip()).read_text() == "x"


# --- rendering ---

@pytest.mark.parametrize("bad", ['"', "\\", ",", "\n", "\x01", "\x7f", "\x85", "{"])
@pytest.mark.parametrize("field", ["root", "extra"])
def test_render_refuses_unsafe_chars(box, bad, field):
    p = f"{box.root}/a{bad}b"
    paths = SandboxPaths(p if field == "root" else box.root, box.scratch, box.snap, box.home,
                         (p,) if field == "extra" else (), box.reads)
    with pytest.raises(ValueError, match=r"^root_unsafe_chars: "):
        render_profile(paths)


def test_profile_hash_follows_the_template(tmp_path, monkeypatch):
    assert profile_hash() == hashlib.sha256(sb.TEMPLATE.read_bytes()).hexdigest()
    copy = tmp_path / "sandbox.sb"
    copy.write_bytes(sb.TEMPLATE.read_bytes() + b"\n; changed\n")
    monkeypatch.setattr(sb, "TEMPLATE", copy)
    assert profile_hash() == hashlib.sha256(copy.read_bytes()).hexdigest()


def test_real_home_profile_names_every_secret(box):
    home = os.path.realpath(os.path.expanduser("~"))
    text = render_profile(SandboxPaths(box.root, box.scratch, box.snap, home, (), box.reads))
    for rel in SECRET_PATHS:
        assert f'(subpath "{home}/{rel}")' in text
    assert box.home not in text
    assert "(allow file-read-metadata)" not in text
    assert "{{" not in text
    secrets_at = text.index(f'(subpath "{home}/.ssh")')
    assert all(m.start() < secrets_at for m in re.finditer(r"\(allow ", text))  # the secret deny comes last


def test_in_sandbox(box):
    assert in_sandbox() is False
    r = sandboxed(box, [sys.executable, "-c", "from gavel.target.sandbox import in_sandbox; print(in_sandbox())"],
                  box.root)
    assert r.stdout.strip() == "True", r.stderr


def test_a_symlinked_secret_is_denied_at_both_ends(box, tmp_path):
    away = Path(os.path.realpath(tmp_path)) / "elsewhere"
    away.mkdir()
    (away / "x").write_text("canary away\n")
    home = Path(box.home)
    shutil.move(str(home / ".aws"), str(tmp_path / "aws-was"))
    (home / ".aws").symlink_to(away)
    text = render_profile(box)
    assert f'(subpath "{home}/.aws")' in text and f'(subpath "{away}")' in text
    paths = SandboxPaths(box.root, box.scratch, box.snap, box.home, (str(away),), box.reads)
    r = sh(paths, f"cat {away}/x")
    refused(r)
    assert "canary" not in r.stdout


# --- nested repositories (review R7) ---

def _host_git(box, *args, cwd=None):
    """Host-side git, unsandboxed, only ever in this test's tmp_path, with the fake home."""
    env = {"PATH": os.environ["PATH"], "HOME": box.home, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd or box.root,
                          env=env, capture_output=True, text=True, check=False)


def _host_side_git_runs_nothing(box, pwned):
    _host_git(box, "init", "-q") if not os.path.isdir(f"{box.root}/.git") else None
    for args in (["status"], ["diff"], ["add", "-A"]):
        _host_git(box, *args)
    assert not os.path.exists(pwned), "a host-side git ran a command the sandbox planted"


def test_nested_repo_with_fsmonitor_is_refused(box):
    """The reviewer's escape: a nested repo with core.fsmonitor, added as a gitlink, ran on host-side git."""
    pwned = f"{box.scratch}/PWNED"
    _host_git(box, "init", "-q")
    r = sh(box, f"mkdir sub && cd sub && git init -q && git -c user.name=t -c user.email=t@t commit -q "
                f"--allow-empty -m x && git config core.fsmonitor 'touch {pwned}; false' && cd .. && git add sub")
    refused(r)
    assert f"{box.root}/sub/.git" in r.stderr, r.stderr  # refused at the nested git init
    assert not os.path.lexists(f"{box.root}/sub/.git")
    _host_side_git_runs_nothing(box, pwned)


@pytest.fixture
def nested(box):
    """A top repo and a nested repo made host-side, before the session."""
    _host_git(box, "init", "-q")
    os.mkdir(f"{box.root}/sub")
    _host_git(box, "init", "-q", cwd=f"{box.root}/sub")
    _host_git(box, "commit", "-q", "--allow-empty", "-m", "n", cwd=f"{box.root}/sub")
    return Path(box.root, "sub")


def test_config_of_an_existing_nested_repo_is_read_only(box, nested):
    pwned = f"{box.scratch}/PWNED"
    before = (nested / ".git" / "config").read_text()
    refused(sh(box, f"cd sub && git config core.fsmonitor 'touch {pwned}; false'"))
    assert (nested / ".git" / "config").read_text() == before
    sh(box, "git add sub")
    _host_side_git_runs_nothing(box, pwned)


@pytest.mark.parametrize("cmd", ["echo x > sub/.git/hooks/pre-commit", "rm -rf sub/.git/hooks",
                                 "echo ../x > sub/.git/commondir", "mkdir sub/.git/worktrees",
                                 "echo > sub/.Git/config", "mv sub/.git sub/g2", "rm -rf sub/.git",
                                 "mkdir -p d/.GIT", "mkdir -p d && echo 'gitdir: ../x' > d/.git",
                                 "mkdir -p d && ln -s ../sub/.git d/.Git"])
def test_git_entries_at_depth_refused(box, nested, cmd):
    refused(sh(box, cmd))
    # rm -rf may empty HEAD/objects (writes inside an existing .git are allowed); .git and its config stay
    assert (nested / ".git").is_dir() and (nested / ".git" / "config").is_file()
    assert not os.path.lexists(f"{box.root}/d/.git")
    assert not (nested / ".git" / "hooks" / "pre-commit").exists()


def test_commits_still_work_in_top_and_nested_repos(box, nested):
    r = sh(box, "echo a > a && git add a && git -c user.name=t -c user.email=t@t commit -q -m top && "
                "cd sub && echo b > b && git add b && git -c user.name=t -c user.email=t@t commit -q -m sub && "
                "git log --oneline | wc -l")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["2"]


def test_a_root_with_regex_characters(tmp_path, fake_home):
    t = Path(os.path.realpath(tmp_path))
    root, scratch = t / "r.o+o(t[x", t / "run" / "scratch"
    root.mkdir()
    scratch.mkdir(parents=True)
    paths = SandboxPaths(str(root), str(scratch), str(t / "run" / "snap"), str(fake_home), (), gavel_reads())
    assert sandboxed(paths, ["/bin/sh", "-c", "echo ok > f"], str(root)).returncode == 0
    assert (root / "f").read_text() == "ok\n"
    refused(sandboxed(paths, ["/bin/sh", "-c", "mkdir -p d/.git"], str(root)))
    assert not (root / "d" / ".git").exists()


# --- folders git takes for a repository without a .git (review R9) ---

def test_bare_repo_chain_is_refused(box):
    """The reviewer's escape: a bare repo turned into a worktree repo with core.fsmonitor needs no .git."""
    pwned = f"{box.scratch}/PWNED"
    _host_git(box, "init", "-q")
    init = sh(box, "git init -q --bare sub4")
    assert init.returncode != 0 and "couldn't set 'HEAD'" in init.stderr, init.stderr  # refused at the HEAD write
    sh(box, f"git -C sub4 config core.bare false; git -C sub4 config core.worktree ..; "
            f"git -C sub4 config core.fsmonitor 'touch {pwned}; false'")  # tried anyway: sub4 is no repository
    assert not os.path.lexists(f"{box.root}/sub4/HEAD")
    deep = Path(box.root, "sub4", "w")
    deep.mkdir(parents=True, exist_ok=True)
    for args in (["status"], ["diff"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "h"]):
        _host_git(box, *args, cwd=str(deep))
    assert not os.path.exists(pwned)


@pytest.mark.parametrize("name", ["d/HEAD", "d/e/head", "HEAD", "d/.git-not/HEAD"])
def test_head_outside_a_git_folder_refused(box, name):
    refused(sh(box, f"mkdir -p {Path(name).parent} && echo ref: refs/heads/x > {name}"))
    assert not os.path.lexists(Path(box.root, name))


@pytest.mark.parametrize("rel", ["rebase-merge/git-rebase-todo", "rebase-apply/next", "sequencer/todo",
                                 "REBASE-MERGE/git-rebase-todo"])
@pytest.mark.parametrize("repo", [".", "sub"])
def test_rebase_and_sequencer_state_refused(box, nested, rel, repo):
    refused(sh(box, f"mkdir -p {repo}/.git/{Path(rel).parent} && echo 'exec touch x' > {repo}/.git/{rel}"))
    assert not os.path.lexists(Path(box.root, repo, ".git", rel))


def test_head_rule_order_last_match_wins(box, nested):
    """The HEAD deny, then the re-allow inside .git, then the .git denies: so .git/HEAD is writable while
    .git/hooks/HEAD and .git/modules/m/HEAD (a gitdir) stay refused."""
    text = render_profile(box)
    deny, allow = text.index("(deny file-write*\n  (regex #\"^"), text.index("(allow file-write*\n  (regex #\"^")
    assert deny < allow < text.index("hooks", allow) and "[Hh][Ee][Aa][Dd]" in text
    assert sh(box, "git checkout -q -b fresh && cd sub && git checkout -q -b fresh2").returncode == 0
    refused(sh(box, "echo x > .git/hooks/HEAD"))
    refused(sh(box, "mkdir -p .git/modules/m && echo x > .git/modules/m/HEAD"))
    assert not os.path.lexists(Path(box.root, ".git", "modules", "m", "HEAD"))


@pytest.mark.parametrize("repo", [".", "sub"])
def test_commit_branch_and_reflog_still_work(box, nested, repo):
    r = sh(box, f"cd {repo} && echo a > a && git add a && git -c user.name=t -c user.email=t@t commit -q -m c && "
                "git checkout -q -b b2 && git log --oneline | wc -l && git branch --show-current && "
                "git reflog | wc -l")
    assert r.returncode == 0, r.stderr
    commits, branch, reflog = r.stdout.split()
    assert branch == "b2" and int(reflog) >= 2 and int(commits) >= 1


# --- round 4 (ruling R10): defence in depth; the controller's git inventory is the guarantee ---

@pytest.mark.parametrize("cmd", ["git init -q --bare .git/e2", "mkdir -p .git/e2 && echo x > .git/e2/config",
                                 "mkdir -p .git/e2/hooks", "mkdir -p .git/x && echo ref: refs/heads/m > .git/x/HEAD",
                                 "mkdir -p .git/logs/refs && echo x > .git/logs/refs/HEAD"])
def test_no_repo_built_inside_a_git_folder(box, nested, cmd):
    refused(sh(box, cmd))
    assert not os.path.lexists(Path(box.root, ".git", "e2", "HEAD")) and not os.path.lexists(
        Path(box.root, ".git", "x", "HEAD"))


@pytest.mark.parametrize("cmd", ["git init -q {s}/x", "echo ref: refs/heads/m > {s}/HEAD", "mkdir {s}/.git"])
def test_scratch_gets_the_git_rules_too(box, cmd):
    refused(sh(box, cmd.format(s=box.scratch)))
    assert not os.path.lexists(f"{box.scratch}/x/.git") and not os.path.lexists(f"{box.scratch}/HEAD")


def test_a_tree_from_private_tmp_cannot_be_moved_in(box):
    """No writable place outside the rules is left (owner, 2026-12-22): a repository cannot be built in
    /private/tmp from inside, and one built there host-side cannot be renamed into ROOT (its source folder is not
    writable from inside). The controller's git inventory stays the second line."""
    outside = _gavel_tmp()
    try:
        refused(sh(box, f"git init -q {outside}"))
        assert not os.path.lexists(outside)
        os.mkdir(outside)
        subprocess.run(["git", "init", "-q", f"{outside}/moved"], check=True, capture_output=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        refused(sh(box, f"mv {outside}/moved {box.root}/moved"))
        assert not os.path.lexists(f"{box.root}/moved") and os.path.isfile(f"{outside}/moved/.git/HEAD")
    finally:
        _remove_gavel_tmp(outside)
"""Start-up refusals for the laptop target's start folder (ROOT) and extra write roots (M3 A2)."""
from __future__ import annotations

import os
import re
import subprocess

from gavel.target.sandbox import SECRET_PATHS

_UNSAFE = re.compile(r'["\\,\x00-\x1f\x7f]')
_EMPTY_TREE_SHA1 = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_EMPTY_TREE_SHA256 = "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"  # so worktree .gitattributes are not read
_WRITABLE_AREA = "/private/tmp"  # shared and writable: a root inside could be renamed away with its parent


class RootRefused(Exception):
    def __init__(self, rule: str, path: str):
        super().__init__(f"{rule}: {path}")
        self.rule, self.path = rule, path


def inside(p: str, base: str, *, fold: bool = True) -> bool:
    # fold: macOS volumes are usually case-insensitive (over-refuses on case-sensitive ones); Linux hosts pass False
    if fold:
        p, base = p.casefold(), base.casefold()
    return p == base or p.startswith(base.rstrip("/") + "/")


def check_root(path: str, *, home: str, court_home: str, gavel_paths: tuple[str, ...]) -> str:
    p, home, court_home = os.path.realpath(path), os.path.realpath(home), os.path.realpath(court_home)

    def refuse(rule: str):
        raise RootRefused(rule, p)

    if not os.path.isdir(p):
        refuse("not_a_directory")
    if _UNSAFE.search(p):
        refuse("root_unsafe_chars")
    if p == "/":
        refuse("is_filesystem_root")
    if inside(home, p):
        refuse("is_home_or_ancestor")
    if inside(p, f"{home}/Library"):
        refuse("in_library")
    if inside(p, court_home) or inside(court_home, p):
        refuse("court_home")
    if any(inside(p, g) or inside(g, p) for g in map(os.path.realpath, gavel_paths)):
        refuse("contains_gavel")
    for s in SECRET_PATHS:
        sp = os.path.realpath(f"{home}/{s}")
        if inside(p, sp) or inside(sp, p):
            refuse("secret")
    if inside(p, _WRITABLE_AREA) or inside(_WRITABLE_AREA, p):
        refuse("inside_writable_area")
    return p


def check_roots(root: str, extra_roots: tuple[str, ...], **same) -> tuple[str, tuple[str, ...]]:
    top = check_root(root, **same)
    extras = tuple(check_root(e, **same) for e in extra_roots)
    everything = (top, *extras)
    for i, a in enumerate(everything):
        for b in everything[i + 1:]:
            if inside(a, b) or inside(b, a):
                raise RootRefused("overlapping_roots", b)
    return top, extras


def safe_git_argv(root: str, *args: str) -> list[str]:
    """Host-side git with the repository's own config unable to run anything (rulings R8, R11).

    For the owner's trusted state only: Gavel runs host-side git over a root only BEFORE an attempt
    (git_warning at prepare), never on what an attempt left behind; the end-of-attempt check reads files.
    """
    return ["git", "-c", "core.fsmonitor=false", "-c", "core.attributesFile=/dev/null", "-c", "core.hooksPath=/dev/null",
            "-c", "safe.bareRepository=explicit", "-c", "diff.ignoreSubmodules=all",
            "-c", "submodule.recurse=false", "-c", "protocol.allow=never", "-C", root, *args]


def safe_git_run(root: str, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    """The one place host-side git runs: pinned argv and a pinned environment (ruling R12)."""
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/var/empty"), "LANG": "en_US.UTF-8",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_SOURCE": _EMPTY_TREE_SHA1,
           "GIT_OPTIONAL_LOCKS": "0"}  # status never refreshes (rewrites) the owner's index

    def run(*a: str):
        return subprocess.run(safe_git_argv(root, *a), check=False, env=env, timeout=timeout,
                              capture_output=True, text=True)

    if args != ("rev-parse", "--show-object-format"):
        fmt = run("rev-parse", "--show-object-format")
        if fmt.returncode == 0 and fmt.stdout.strip() == "sha256":
            env["GIT_ATTR_SOURCE"] = _EMPTY_TREE_SHA256
    return run(*args)


def git_warning(root: str) -> str | None:
    try:
        drivers = safe_git_run(root, "config", "--get-regexp",
                               r"^(filter|diff)\.(.*\.)?(clean|smudge|process|textconv|command|external)$")
        if drivers.returncode == 0 and drivers.stdout.strip():  # status would run a (possibly planted) driver
            return "git filters configured; not checked"
        r = safe_git_run(root, "status", "--porcelain")
    except subprocess.TimeoutExpired:
        return "git timed out; not checked"
    if r.returncode != 0:
        return "not a git repository" if "not a git repository" in r.stderr else "git status failed; not checked"
    return "uncommitted changes" if r.stdout.strip() else None

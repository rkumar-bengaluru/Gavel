"""Start-up refusals for the laptop target's start folder (ROOT) and extra write roots (M3 A2)."""
from __future__ import annotations

import os
import re
import subprocess

from gavel.target.sandbox import SECRET_PATHS

_UNSAFE = re.compile(r'["\\,\x00-\x1f\x7f]')
_WRITABLE_AREA = "/private/tmp"  # shared and writable: a root inside could be renamed away with its parent


class RootRefused(Exception):
    def __init__(self, rule: str, path: str):
        super().__init__(f"{rule}: {path}")
        self.rule, self.path = rule, path


def _inside(p: str, base: str) -> bool:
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
    if _inside(home, p):
        refuse("is_home_or_ancestor")
    if _inside(p, f"{home}/Library"):
        refuse("in_library")
    if _inside(p, court_home) or _inside(court_home, p):
        refuse("court_home")
    if any(_inside(p, g) or _inside(g, p) for g in map(os.path.realpath, gavel_paths)):
        refuse("contains_gavel")
    for s in SECRET_PATHS:
        sp = os.path.realpath(f"{home}/{s}")
        if _inside(p, sp) or _inside(sp, p):
            refuse("secret")
    if _inside(p, _WRITABLE_AREA):
        refuse("inside_writable_area")
    return p


def check_roots(root: str, extra_roots: tuple[str, ...], **same) -> tuple[str, tuple[str, ...]]:
    top = check_root(root, **same)
    extras = tuple(check_root(e, **same) for e in extra_roots)
    everything = (top, *extras)
    for i, a in enumerate(everything):
        for b in everything[i + 1:]:
            if _inside(a, b) or _inside(b, a):
                raise RootRefused("overlapping_roots", b)
    return top, extras


def safe_git_argv(root: str, *args: str) -> list[str]:
    """Host-side git with the repository's own config unable to run anything (ruling R8)."""
    return ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-c", "safe.bareRepository=explicit", "-c", "diff.ignoreSubmodules=all",
            "-c", "submodule.recurse=false", "-C", root, *args]


def git_warning(root: str) -> str | None:
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/var/empty"), "LANG": "en_US.UTF-8"}
    r = subprocess.run(safe_git_argv(root, "status", "--porcelain"), check=False, env=env,
                       capture_output=True, text=True)
    if r.returncode != 0:
        return "not a git repository"
    return "uncommitted changes" if r.stdout.strip() else None

"""The laptop sandbox: the Seatbelt profile gavel-target runs inside (M3 A2, design 4.1).

`sandbox.sb` is the template; `render_profile` fills its placeholders with physical paths; its SHA-256 is the
launch fact `profile_hash`. Findings behind each rule: docs/spikes/m3a2-seatbelt.md.
"""

from __future__ import annotations

import ctypes
import functools
import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TEMPLATE = Path(__file__).with_name("sandbox.sb")
_PKG = os.path.realpath(Path(__file__).parent.parent)  # the gavel package folder

# Relative to the home folder: denied for reads and writes, after every allow.
SECRET_PATHS: tuple[str, ...] = (".ssh", ".aws", ".azure", ".config/gcloud", ".gnupg", ".admin", ".edge0",
                                 "Library/Keychains", ".docker")
# At the top of every write root; a trailing "/" marks a folder protected with everything under it.
PROTECTED_NAMES: tuple[str, ...] = (".git/hooks", ".git/config", ".gitconfig", ".bashrc", ".bash_profile",
                                    ".profile", ".zshrc", ".zshenv", ".zprofile", ".zlogin", ".mcp.json",
                                    ".claude/", ".codex/", ".gavel/", ".git/commondir", ".git/config.worktree",
                                    ".git/worktrees/", ".git/modules/")
_FOLDERS = (".git/hooks",)  # protected names that are folders without a trailing "/"
# Readable folders the template names itself; their ancestors need a path lookup (stat) too.
_SYSTEM_READS = ("/opt/homebrew", "/private/etc", "/private/tmp", "/private/var/select/sh")


@dataclass(frozen=True)
class SandboxPaths:
    """Physical paths (no symlink in them): Seatbelt matches the resolved path."""
    root: str
    scratch: str
    snap: str
    home: str
    extra_roots: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()  # named read-only entries: Gavel's installation, interpreter, developer folder


def _lit(path: str) -> str:
    if any(c in '"\\,{}' or ord(c) < 32 or 127 <= ord(c) <= 159 for c in path):
        raise ValueError(f"root_unsafe_chars: {path}")
    return f'"{path}"'


def _rules(kind: str, paths) -> str:
    return "\n  ".join(f"({kind} {_lit(p)})" for p in paths)


def _ci(word: str) -> str:
    """Case-insensitive SBPL regex for a fixed word (APFS is case-insensitive): .git -> \\.[Gg][Ii][Tt]."""
    return "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else re.escape(c) for c in word)


_GIT = _ci(".git")
# inside any .git, at any depth: read-only
_GIT_GUARDED = "|".join(_ci(n) for n in ("config", "config.worktree", "commondir"))
_GIT_GUARDED_DIRS = "|".join(_ci(n) for n in ("hooks", "worktrees", "modules",
                                              # a todo list with exec lines runs on a host-side --continue
                                              "rebase-merge", "rebase-apply", "sequencer"))
_HEAD = _ci("HEAD")


def _rx(root: str) -> str:
    _lit(root)
    return re.sub(r"([.+*?()\[\]|^$])", r"\\\1", root)  # every regex metacharacter a safe path can hold


def _head_rules(root: str) -> tuple[str, str]:
    """git takes a folder with a HEAD file for a repository (a bare one needs no .git): no HEAD anywhere, then
    HEAD only at exactly .git/HEAD and .git/logs/HEAD (no repo built under .git/<x>/). Rendered deny first, allow second."""
    e = _rx(root)
    return f'(regex #"^{e}/(.*/)?{_HEAD}$")', f'(regex #"^{e}(/.*)?/{_GIT}/({_ci("logs")}/)?{_HEAD}$")'


def _git_anywhere(root: str) -> list[str]:
    """No .git entry (folder, gitdir: file or link) is created, replaced or removed at any depth, and no git
    config or hook of any repo changes: a host-side git in the root would otherwise run what the model planted."""
    e = _rx(root)
    return [f'(regex #"^{e}(/.*)?/{_GIT}$")',
            f'(regex #"^{e}(/.*)?/{_GIT}/(.*/)?({_GIT_GUARDED})$")',
            f'(regex #"^{e}(/.*)?/{_GIT}/(.*/)?({_GIT_GUARDED_DIRS})(/.*)?$")']


def _ancestors(paths) -> list[str]:
    """Every folder above an allowed path, for stat and path lookup only (no listing, no contents)."""
    out = set()
    for p in paths:
        while (p := os.path.dirname(p)) not in out:
            out.add(p)
            if p == "/":
                break
    return sorted(out)


def _link_hops(path: str) -> list[str]:
    """The symlinks a lookup of `path` passes through (Gavel's .venv/bin/python -> uv's versionless link)."""
    hops, p = [], os.path.abspath(path)
    while len(hops) < 40:
        parts = p.split("/")
        pre = next((q for i in range(2, len(parts) + 1) if os.path.islink(q := "/".join(parts[:i]))), None)
        if pre is None:
            break
        hops.append(pre)
        rest = parts[len(pre.split("/")):]
        p = os.path.normpath(os.path.join(os.path.dirname(pre), os.readlink(pre), *rest))
    return hops


def _secrets(home: str) -> list[str]:
    # a secret folder that is a symlink is denied at both ends; realpath only, its contents are never read
    paths = [f"{home}/{s}" for s in SECRET_PATHS]
    return [*paths, *(r for p in paths if (r := os.path.realpath(p)) != p)]


def render_profile(paths: SandboxPaths) -> str:
    roots = (paths.root, paths.scratch, *paths.extra_roots)
    writable = (paths.root, *paths.extra_roots)
    home = paths.home
    reads = [f"(subpath {_lit(r)})" for r in paths.reads]
    if _PKG in paths.reads:  # the editable install puts the repo on sys.path: Python lists it, never reads it
        reads.append(f"(literal {_lit(os.path.dirname(_PKG))})")
    protected = []
    for r in writable:
        for name in PROTECTED_NAMES:
            kind = "subpath" if name.endswith("/") or name in _FOLDERS else "literal"
            protected.append(f"({kind} {_lit(f'{r}/{name.rstrip("/")}')})")
    home_reads = (f"{home}/.gitconfig", f"{home}/.config/git")
    fill = {
        "LOOKUPS": _rules("literal", sorted({*_ancestors([*_SYSTEM_READS, *home_reads, *paths.reads, *roots]),
                                             *_link_hops(sys.executable)})),
        "HOME_READS": _rules("literal", home_reads[:1]) + "\n  " + _rules("subpath", home_reads[1:]),
        "READS": "\n  ".join(reads),
        "WRITE_ROOTS": _rules("subpath", roots),
        "SNAP": _lit(paths.snap)[1:-1],
        "ROOT_LITERALS": _rules("literal", roots),
        "HEAD_DENY": "\n  ".join(_head_rules(r)[0] for r in roots),
        "HEAD_ALLOW": "\n  ".join(_head_rules(r)[1] for r in roots),
        "GIT_DIRS": "\n  ".join([_rules("literal", [f"{r}/.git" for r in writable]),
                                  *(g for r in roots for g in _git_anywhere(r))]),  # scratch too
        "PROTECTED": "\n  ".join(protected),
        "SECRETS": _rules("subpath", _secrets(home)),
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda m: fill[m.group(1)], TEMPLATE.read_text())  # one pass


def profile_hash() -> str:
    return hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()


@functools.cache
def developer_dir() -> str:
    try:
        out = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, check=True).stdout
        if out.strip():
            return os.path.realpath(out.strip())
    except (OSError, subprocess.CalledProcessError):
        pass
    if os.path.isdir("/Library/Developer/CommandLineTools"):
        return "/Library/Developer/CommandLineTools"
    raise RuntimeError("no developer folder: xcode-select -p failed and /Library/Developer/CommandLineTools is absent")


@functools.cache
def gavel_reads() -> tuple[str, ...]:
    return (os.path.realpath(sys.base_prefix), os.path.realpath(sys.prefix), _PKG, developer_dir())


def server_env(scratch: str, home: str) -> dict[str, str]:
    """Exactly these four names reach the server: the developer folder first, so git and python3 skip xcrun."""
    return {"PATH": f"{developer_dir()}/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
            "HOME": home, "LANG": "en_US.UTF-8", "TMPDIR": scratch}


def in_sandbox() -> bool:
    check = ctypes.CDLL(None).sandbox_check
    check.argtypes, check.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int], ctypes.c_int
    return check(os.getpid(), None, 0) == 1

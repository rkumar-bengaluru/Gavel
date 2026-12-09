"""Config fingerprint recorded in each run's ``run.started`` event."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

from gavel import __version__
from gavel.core.canon import sha256_hex

_GIT_TIMEOUT_S = 5.0
_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(args: list[str], cwd: Path) -> str | None:
    """Run a git command and return its stdout, or None on any failure."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_GIT_TIMEOUT_S,
            check=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return None
    return result.stdout


def collect_fingerprint(extra: dict[str, Any], *, repo_root: Path | None = None) -> dict[str, Any]:
    """Return the config fingerprint, merging ``extra`` and adding ``fingerprint_hash``.

    ``git_sha`` is "unknown" and ``git_dirty`` is None when git is unavailable or
    ``repo_root`` is not a git work tree. ``repo_root`` defaults to the repository
    containing the gavel package.
    """
    cwd = repo_root if repo_root is not None else _DEFAULT_REPO_ROOT

    sha_out = _git(["rev-parse", "HEAD"], cwd)
    git_sha = sha_out.strip() if sha_out else "unknown"
    git_dirty: bool | None = None
    if sha_out is not None:
        status_out = _git(["status", "--porcelain"], cwd)
        if status_out is not None:
            git_dirty = bool(status_out.strip())

    fingerprint: dict[str, Any] = {
        "gavel_version": __version__,
        "git_sha": git_sha,
        "git_dirty": git_dirty,
        "python_version": sys.version.split()[0],
        "os_build": platform.version(),
        "powershell_version": None,
        **extra,
    }
    fingerprint["fingerprint_hash"] = sha256_hex(fingerprint)
    return fingerprint

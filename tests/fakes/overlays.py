"""Test helpers: a copy of the shipped manifests with description overlays appended (M6 D14)."""

from __future__ import annotations

import shutil
from pathlib import Path

from gavel.tools import MANIFEST_ROOT

PROFILE = "small-x"


def overlay_yaml(alias: str | None, profile: str = PROFILE) -> str:
    a = f"    alias: {alias}\n" if alias else ""
    return f"\ndescription_overlays:\n  {profile}:\n    description: \"Count words.\\nPrivilege: read.\"\n{a}"


def tree(tmp_path: Path, **edits: tuple[str, str, str]) -> Path:
    """A copy of the shipped manifests with overlay text appended to the named files: name -> (dir, tool, yaml)."""
    root = tmp_path / "manifests"
    shutil.copytree(MANIFEST_ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
    for directory, tool, text in edits.values():
        path = root / directory / f"{tool}.yaml"
        path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n" + text, encoding="utf-8")
    return root

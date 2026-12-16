"""Test helpers: a copy of the shipped manifests with description overlays appended (M6 D14)."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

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


OVTEST = "m6-ovtest"  # M6b Task 4: a test-only candidate overlay name (never a profile name, never shipped)


def overlay_manifest_root(tmp_path: Path, aliases: dict[str, str]) -> Path:
    """A copy of the shipped manifests in which each canonical tool in `aliases` declares overlay `m6-ovtest` giving it
    that alias (and a description that names only the alias), for an arm with `overlay: m6-ovtest`. Tests point
    `gavel.tools.MANIFEST_ROOT` at it; the shipped manifests are never written."""
    root = tmp_path / "ov-manifests"
    shutil.copytree(MANIFEST_ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
    for tool, alias in aliases.items():
        (path,) = root.glob(f"*/{tool}.yaml")
        risk = yaml.safe_load(path.read_text(encoding="utf-8"))["risk"]
        text = (f"\ndescription_overlays:\n  {OVTEST}:\n    description: \"Do {alias}.\\nPrivilege: {risk}.\"\n"
                f"    alias: {alias}\n")
        path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n" + text, encoding="utf-8")
    return root

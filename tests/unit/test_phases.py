"""The phase layout and prompts (M6 D8, P12): read as resources, never imported; hashed with the layout."""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

from gavel.core import phases

ROOT = Path(__file__).resolve().parents[2]


def test_category_prompt_lists_the_categories_in_order():
    text = phases.category_prompt(["services", "network"])
    assert "- services\n- network" in text and "{categories}" not in text
    assert "one or two category names" in text


def test_layout_names_each_phase_prompt_and_its_tools():
    assert phases.PHASE_LAYOUT["category"]["tools"] == "none"
    assert phases.PHASE_LAYOUT["single"]["tools"] == "core_then_exposure"
    for row in phases.PHASE_LAYOUT.values():
        assert not row["prompt"] or phases.phase_prompt(row["prompt"])


def test_prompts_hash_is_stable_and_follows_layout_and_files(tmp_path, monkeypatch):
    base = phases.prompts_hash()
    assert base == phases.prompts_hash()
    monkeypatch.setattr(phases, "PHASE_LAYOUT", {**phases.PHASE_LAYOUT, "extra": {"prompt": "", "tools": "none"}})
    assert phases.prompts_hash() != base
    monkeypatch.undo()
    copy = tmp_path / "v1"
    shutil.copytree(phases.PROMPTS, copy)
    monkeypatch.setattr(phases, "PROMPTS", copy)
    assert phases.prompts_hash() == base
    (copy / "category.md").write_bytes((copy / "category.md").read_bytes() + b" ")
    assert phases.prompts_hash() != base


def test_core_never_imports_the_prompts_package():
    """P12: the prompt files are resources; gavel/core imports no gavel.prompts module."""
    for path in (ROOT / "gavel" / "core").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n.startswith("gavel.prompts") for n in names), path.name

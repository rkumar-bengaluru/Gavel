"""The phase layout and prompts (M6 D8, P12): read as resources, never imported; hashed with the layout."""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

import pytest

from gavel.core import phases
from gavel.core.exposure import CatalogueEntry
from gavel.models.base import ToolSpec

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


C = ["services_get", "services_stop"]


def test_selection_parse():
    assert phases.parse_selection("services_get: YES\nservices_stop: NO", C) == \
        ("services_get", ("services_get",), "strict")
    assert phases.parse_selection("I'd say services_get: yes because", C) == (None, (), "failed")  # F18: anchored
    assert phases.parse_selection("services_get: YES\nnoise", C)[2] == "recovered"
    assert phases.parse_selection("no idea", C) == (None, (), "failed")


def test_selection_parse_first_yes_wins_and_every_yes_is_kept():
    assert phases.parse_selection("services_stop: yes\nservices_get: YES", C) == \
        ("services_stop", ("services_stop", "services_get"), "strict")
    assert phases.parse_selection("services_get: NO\nservices_stop: NO", C) == (None, (), "strict")  # no YES: omission
    assert phases.parse_selection("ghost: YES\nservices_get: YES", C) == ("services_get", ("services_get",), "recovered")
    assert phases.parse_selection("services_get: YES\nservices_get: NO\nservices_stop: NO", C)[2] == "recovered"
    assert phases.parse_selection("services_get: YESTERDAY", C)[2] == "failed"


def test_selection_and_arguments_prompts():
    entries = [CatalogueEntry("services_get", "services", "read", (), "Get one\nservice.", "d"),
               CatalogueEntry("finish", "gavel", "read", (), "End the task.", "d")]
    text = phases.selection_prompt(entries)
    assert "\nservices_get: Get one service.\nfinish: End the task.\n" in text and "{candidates}" not in text
    assert "example_tool: YES" in text
    spec = ToolSpec(name="t", description="uses {schema} and {name}", input_schema={"type": "object", "b": 1, "a": 2})
    out = phases.arguments_prompt(spec)
    assert "You chose the tool t." in out and "uses {schema} and {name}" in out  # one pass: no re-substitution
    assert out.index('"a": 2') < out.index('"b": 1') and "one JSON object" in out


def test_parse_json_object():  # P15: D9's JSON rule
    assert phases.parse_json_object('{"name": "Fax"}') == ({"name": "Fax"}, "strict")
    assert phases.parse_json_object('ok:\n```json\n{"name": "Fax"}\n```')[1] == "recovered"
    assert phases.parse_json_object('{"a": 1} and {"b": 2}') == (None, "failed")  # two candidates: never picked


@pytest.mark.parametrize(("text", "found"), [
    ('ok:\n```json\n{"a": 1}\n```', ['{"a": 1}']),
    ('```\n{"a": 1}\n```', ['{"a": 1}']),
    ('use {"a": {"b": 2}} here', ['{"a": {"b": 2}}']),  # a nested object is part of its top-level one
    ('{"a": "}{"} x', ['{"a": "}{"}']),  # braces inside a string do not close it
    ('```json\n{"a": 1}\n```\nand {"b": 2}', ['{"a": 1}', '{"b": 2}']),  # fenced, then bare
    ('```python\nx = {"a": 1}\n```', []),  # another language: neither a candidate nor scanned
    ('{"a": 1', []),  # unbalanced
])
def test_object_candidates(text, found):
    assert phases.object_candidates(text) == found


@pytest.mark.parametrize("text", [
    '```json\n{"a": 1}\n```\nand {"b": 2}',  # F18: a fenced block plus a bare object is two candidates
    '[1, 2]', 'no object here', '{"a": NaN}', '```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```',
])
def test_parse_json_object_failures(text):
    assert phases.parse_json_object(text) == (None, "failed")


def test_object_inside_fence_counted_once():
    assert phases.parse_json_object('```json\n{"a": 1}\n```') == ({"a": 1}, "recovered")


def test_selection_prompt_example_answer_parses_strict():
    """The answer form the prompt shows must be one the anchored parser (F18) reads: bare `name: YES` lines."""
    text = phases.selection_prompt([CatalogueEntry("example_tool", "x", "read", (), "A.", "A."),
                                    CatalogueEntry("other_tool", "x", "read", (), "B.", "B.")])
    example = [ln for ln in text.splitlines() if ln.endswith((": YES", ": NO")) and ln.startswith(("example", "other"))]
    assert example == ["example_tool: YES", "other_tool: NO"] and "`" not in text
    assert phases.parse_selection("\n".join(example), ["example_tool", "other_tool"]) == \
        ("example_tool", ("example_tool",), "strict")

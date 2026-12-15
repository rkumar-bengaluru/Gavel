"""The text-fallback call parse (M6 D9, F18, P15): strict, recovered or failed; two candidates never pick one."""

from __future__ import annotations

from gavel.core.exposure import CatalogueEntry
from gavel.core.phases import parse_fallback_call, text_fallback_prompt
from gavel.models.base import ToolSpec

CALL = '{"tool": "services_get", "args": {"name": "Fax"}}'


def test_strict_and_recovered():
    assert parse_fallback_call(CALL) == (("services_get", {"name": "Fax"}), "strict")
    assert parse_fallback_call(f"  {CALL}\n")[1] == "strict"
    text = 'Sure:\n```json\n{"tool": "services_get", "args": {}}\n```'
    assert parse_fallback_call(text) == (("services_get", {}), "recovered")
    assert parse_fallback_call(f"I will call it now. {CALL} That should do.") == (("services_get", {"name": "Fax"}), "recovered")
    assert parse_fallback_call(f"```\n{CALL}\n```")[1] == "recovered"


def test_two_json_objects_is_failed_parse():
    assert parse_fallback_call(f"{CALL}\nor\n{CALL}") == (None, "failed")
    assert parse_fallback_call(f"```json\n{CALL}\n```\n```json\n{CALL}\n```") == (None, "failed")


def test_fenced_plus_bare_object_is_failed_parse():
    assert parse_fallback_call(f"```json\n{CALL}\n```\nThen maybe {CALL}") == (None, "failed")


def test_object_inside_fence_counted_once():
    assert parse_fallback_call(f"Here:\n```json\n{CALL}\n```\nDone.")[1] == "recovered"
    assert parse_fallback_call(f"```\n{CALL}\n```")[0] == ("services_get", {"name": "Fax"})


def test_non_object_args_failed():
    for text in ('{"tool": "services_get", "args": [1]}', '{"tool": "services_get", "args": "Fax"}',
                 '{"tool": "services_get", "args": null}', '{"tool": 3, "args": {}}', '{"tool": "", "args": {}}',
                 '{"tool": "services_get"}', '{"args": {}}', '{"tool": "services_get", "args": {}, "extra": 1}',
                 '["services_get", {}]', "no call here", "", "{not json}"):
        assert parse_fallback_call(text) == (None, "failed"), text


def test_text_fallback_prompt_lists_every_candidate_in_order_with_its_schema():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    specs = {n: ToolSpec(name=n, description=f"{n} long description", input_schema=schema) for n in ("b_tool", "a_tool")}
    cands = [CatalogueEntry(n, "x", "read", (), f"{n} summary", f"{n} long description") for n in ("b_tool", "a_tool")]
    prompt = text_fallback_prompt(cands, specs)
    assert prompt.index("b_tool") < prompt.index("a_tool")
    assert "b_tool summary" in prompt and '"required":["name"]' in prompt and "{candidates}" not in prompt

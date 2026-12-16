"""`lint_tool` (M6 D14, design 7.5): hard errors against the definition and recorded results, advisory smells."""

from __future__ import annotations

from gavel.tools.lint import lint_tool
from gavel.tools.manifest import ToolManifest
from gavel.tools.registry import ToolDefinition

SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}, "limit": {"type": "integer", "default": 10}}}
D = ToolDefinition("s", "services_get", "Get a service.", SCHEMA)
GOOD = ("Get one service by name. Use when you know the service name; do not use it to list services.\n"
        "Takes name and limit. Returns its status. Example: name Spooler.\nPrivilege: destructive.")


def manifest(**overlay) -> ToolManifest:
    return ToolManifest.model_validate({
        "tool": "services_get", "server": "s", "category": "services", "model_visible": True, "risk": "destructive",
        "display": {"enums": {"Status": "service_status"}},
        "description_overlays": {"p": {"description": GOOD, **overlay}}})


def test_clean_overlay_has_neither_errors_nor_smells():
    r = lint_tool(manifest(), D, "p")
    assert (r.errors, r.smells) == ([], [])


def test_lint_privilege_line_and_enums():
    r = lint_tool(manifest(description="Get a service. Returns Status."), D, "p")
    assert any("must end with the line 'Privilege: destructive.'" in e for e in r.errors)
    r = lint_tool(manifest(returns={"Status": ["Running", "Bogus"]}), D, "p")
    [e] = r.errors
    assert "'Bogus'" in e and "'Running'" not in e


def test_lint_enum_names_may_come_from_the_schema_enum():
    schema = {"properties": {"mode": {"type": "string", "enum": ["fast", "slow"]}}}
    m = ToolManifest.model_validate({
        "tool": "t", "server": "s", "category": "c", "model_visible": True, "risk": "read",
        "description_overlays": {"p": {"description": "x\nPrivilege: read.", "returns": {"mode": ["fast", "odd"]}}}})
    assert [e for e in lint_tool(m, ToolDefinition("s", "t", "d", schema), "p").errors if "'odd'" in e]
    assert not [e for e in lint_tool(m, ToolDefinition("s", "t", "d", schema), "p").errors if "'fast'" in e]


def test_lint_defaults_must_match_the_schema_default():
    assert lint_tool(manifest(defaults={"limit": 10}), D, "p").errors == []
    [e] = lint_tool(manifest(defaults={"limit": 20}), D, "p").errors
    assert "'limit'" in e and "20" in e and "10" in e
    [e] = lint_tool(manifest(defaults={"name": "x"}), D, "p").errors
    assert "no schema default" in e


def test_lint_returns_against_recorded_results():
    m = manifest(returns={"Status": ["Running"], "DisplayName": "the name"})
    seen = [{"Status": "Running", "DisplayName": "Print Spooler"}, [{"Other": 1}]]
    assert lint_tool(m, D, "p", seen).errors == []
    [e] = lint_tool(m, D, "p", [{"Status": "Running"}]).errors
    assert "'DisplayName'" in e and "no recorded result" in e
    assert lint_tool(m, D, "p", []).errors == []  # nothing recorded: nothing to compare with


def test_lint_smells_are_advisory():
    r = lint_tool(manifest(description="The best, most powerful way to always get a service.\nPrivilege: destructive."),
                  D, "p")
    assert r.errors == []
    joined = "\n".join(r.smells)
    for part in ("no use-when", "no do-not-use", "no example", "no return shape", "parameter 'limit'", "'best'",
                 "'powerful'", "'always'"):
        assert part in joined


def test_lint_only_the_named_profile():
    assert lint_tool(manifest(description="bad"), D, "other") == lint_tool(manifest(), D, "other")
    assert lint_tool(manifest(description="bad"), D, None).errors

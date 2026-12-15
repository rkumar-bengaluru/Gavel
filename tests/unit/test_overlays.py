"""Description overlays and aliases on manifests (M6 D14, design 5.2): the load-time refusals (Review Focus 1, F28),
what the registry shows the model, and that an unused overlay changes nothing about a manifest or its hash (P2)."""

from __future__ import annotations

import pytest
from fakes.overlays import PROFILE, overlay_yaml, tree

from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import ManifestError, ToolManifest, load_manifests
from gavel.tools.registry import ToolDefinition, ToolRegistry

WAM = "windows-admin-mcp"


def test_alias_clash_refuses_load(tmp_path):
    """Review Focus 1: an alias equal to another manifest's tool name."""
    root = tree(tmp_path, a=("windows_admin_mcp", "services_list", overlay_yaml("services_get")))
    with pytest.raises(ManifestError, match="alias 'services_get'.*already a tool name"):
        load_manifests(root)


def test_alias_equal_to_own_name_or_core_tool_refused(tmp_path):
    with pytest.raises(ManifestError, match="already a tool name"):
        load_manifests(tree(tmp_path / "a", a=("windows_admin_mcp", "services_list", overlay_yaml("services_list"))))
    with pytest.raises(ManifestError, match="alias 'finish'"):
        load_manifests(tree(tmp_path / "b", a=("windows_admin_mcp", "services_list", overlay_yaml("finish"))))


def test_core_tool_is_never_aliased(tmp_path):
    with pytest.raises(ManifestError, match="a core tool is never aliased"):
        load_manifests(tree(tmp_path, a=("gavel", "search_tools", overlay_yaml("find_tools"))))


def test_alias_shape_refused(tmp_path):
    for bad in ("Stop-Service", "x", "1abc", "a" * 65):
        with pytest.raises(ManifestError, match="alias"):
            load_manifests(tree(tmp_path / f"s{len(bad)}{bad[0]}", a=("toy", "word_count", overlay_yaml(f'"{bad}"'))))


def test_alias_of_hidden_tool_refuses_load(tmp_path):
    """Review Focus 1: an alias is a model-facing name; a tool the model never sees has none."""
    root = tree(tmp_path, a=("gavel_probes", "probe_svc_state", overlay_yaml("service_state")))
    with pytest.raises(ManifestError, match="not model_visible"):
        load_manifests(root)


def test_one_alias_for_two_tools_in_one_profile_refused_but_not_across_profiles(tmp_path):
    edits = {"a": ("windows_admin_mcp", "services_list", overlay_yaml("list_all")),
             "b": ("windows_admin_mcp", "processes_list", overlay_yaml("list_all"))}
    with pytest.raises(ManifestError, match="is also"):
        load_manifests(tree(tmp_path / "same", **edits))
    edits["b"] = ("windows_admin_mcp", "processes_list", overlay_yaml("list_all", "other-profile"))
    assert load_manifests(tree(tmp_path / "other", **edits))


def test_alias_equal_to_manifestless_definition_refused(tmp_path):
    """F28: `machine_summary` has no manifest, so only the definitions can name it; refused when they arrive."""
    manifests = load_manifests(tree(tmp_path, a=("windows_admin_mcp", "services_list", overlay_yaml("machine_summary"))))
    registry = ToolRegistry(manifests, {})
    registry.set_definitions(WAM, [ToolDefinition(WAM, "services_list", "d", {})], impl="winsim")  # fine
    with pytest.raises(ManifestError, match="alias 'machine_summary'.*tool name"):
        registry.set_definitions(WAM, [ToolDefinition(WAM, "machine_summary", "d", {})], impl="winsim")
    with pytest.raises(ManifestError, match="alias 'machine_summary'"):
        registry.set_definitions("other", [ToolDefinition("other", "machine_summary", "d", {})], impl="test")


def test_registry_refuses_manifests_with_a_clash(tmp_path):
    """A policy bundle's manifests reach the registry without load_manifests' check of the shipped tree."""
    manifests = load_manifests(MANIFEST_ROOT)
    key = (WAM, "services_list")
    ov = ToolManifest.model_validate({"tool": "x", "server": "s", "category": "c", "model_visible": True, "risk": "read",
                                      "description_overlays": {PROFILE: {"description": "d", "alias": "services_get"}}})
    manifests[key] = manifests[key].model_copy(update={"description_overlays": ov.description_overlays})
    with pytest.raises(ManifestError, match="already a tool name"):
        ToolRegistry(manifests, {})


def test_overlay_is_what_the_model_sees(tmp_path, monkeypatch):
    root = tree(tmp_path, a=("toy", "word_count", overlay_yaml("count_words")))
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", root)
    plain = local_registry(profile_name="other")
    shown = local_registry(profile_name=PROFILE)
    assert [s.name for s in plain.specs()] == ["word_count"] and not plain.aliases() and not plain.overlay_declared
    [spec] = shown.specs()
    assert (spec.name, spec.description) == ("count_words", "Count words.\nPrivilege: read.")
    assert spec.input_schema == plain.specs()[0].input_schema
    assert shown.aliases() == {"count_words": "word_count"} and shown.overlay_declared
    assert shown.resolve("count_words") is None and shown.resolve("word_count") is not None  # gates see canonical names
    assert local_registry().overlay_profile is None and not local_registry().overlay_declared


def test_manifest_without_overlay_dumps_and_hashes_as_before():
    """P2: the key is absent, so every shipped manifest and the frontier bundle hash are unchanged."""
    m = load_manifests(MANIFEST_ROOT)[(WAM, "services_get")]
    assert "description_overlays" not in m.model_dump(mode="json")
    declared = m.model_copy(update={"description_overlays": {}})
    assert declared.hash() == m.hash()

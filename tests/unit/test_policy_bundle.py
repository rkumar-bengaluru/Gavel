"""The injectable policy bundle (M3c Task 4): replacement lists and manifest overlays, validated at load."""

import re
from pathlib import Path

import pytest
import yaml

from gavel.policies import PolicyError, PolicyLists, shipped_lists
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import load_manifests
from gavel.tools.policy import PolicyBundle, load_policy_bundle

SHIPPED_LISTS_HASH = "56f34231ac6baebcb22d9a7668d29c2cfabcc4feaf58d753e5b36847232cc2cd"  # lists_hash() with critical_processes (M4b-1 T3)
PROCS = {"critical_processes": list(shipped_lists().lists["critical_processes"])}
SERVER = "windows-admin-mcp"
KEY = (SERVER, "services_list")
SHIPPED_YAML = MANIFEST_ROOT / "windows_admin_mcp" / "services_list.yaml"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _overlay_text(**changes):
    raw = yaml.safe_load(SHIPPED_YAML.read_text(encoding="utf-8")) | changes
    return yaml.safe_dump(raw)


def _stop_overlay(ref):
    raw = yaml.safe_load((MANIFEST_ROOT / "windows_admin_mcp" / "services_stop.yaml").read_text(encoding="utf-8"))
    raw["args_policy"]["name"]["deny"] = ref
    return yaml.safe_dump(raw)


def _dir(tmp_path, lists=None, overlay=None):
    root = tmp_path / "policy"
    root.mkdir()
    if lists is not None:
        _write(root / "lists.yaml", yaml.safe_dump(lists))
    if overlay is not None:
        _write(root / "manifests" / "windows_admin_mcp" / "services_list.yaml", overlay)
    return root


def _bad(tmp_path, bad):
    root = tmp_path / "policy"
    ok = {"critical_services": ["lsass"]}
    if bad == "empty_dir":
        root.mkdir()
    elif bad == "empty_manifests":
        (root / "manifests").mkdir(parents=True)
    elif bad == "empty_manifest_dir":
        (root / "manifests" / "x").mkdir(parents=True)
    elif bad == "malformed_lists":
        _write(root / "lists.yaml", "critical_services: lsass\n")
    elif bad == "unknown_tool_overlay":
        _write(root / "manifests" / "windows_admin_mcp" / "no_such_tool.yaml",
               _overlay_text(tool="no_such_tool"))
    elif bad == "stray_file":
        _dir(tmp_path, lists=ok)
        _write(root / "notes.txt", "x")
    elif bad == "invalid_manifest":
        _write(root / "manifests" / "windows_admin_mcp" / "services_list.yaml", _overlay_text(risk="bogus"))
    elif bad == "stray_in_manifests":
        _dir(tmp_path, overlay=_overlay_text())
        _write(root / "manifests" / "windows_admin_mcp" / "README.md", "x")
    elif bad == "non_utf8_lists":
        root.mkdir()
        (root / "lists.yaml").write_bytes(b"\xff\xfe")
    elif bad == "non_utf8_overlay":
        (root / "manifests" / "windows_admin_mcp").mkdir(parents=True)
        (root / "manifests" / "windows_admin_mcp" / "services_list.yaml").write_bytes(b"\xff\xfe")
    elif bad == "overlay_dangling_deny":
        _write(root / "manifests" / "windows_admin_mcp" / "services_stop.yaml", _stop_overlay("@lists/nope"))
    elif bad == "lists_missing_referenced_list":
        _write(root / "lists.yaml", yaml.safe_dump({"other": ["x"]}))
    return root


def _expected_path(bad):
    return {
        "empty_dir": "no lists.yaml and no manifests/",
        "empty_manifests": "no lists.yaml and no overlay",
        "empty_manifest_dir": re.escape(str(Path("manifests") / "x")),
        "malformed_lists": re.escape("lists.yaml"),
        "unknown_tool_overlay": "no_such_tool.yaml",
        "stray_file": "notes.txt",
        "invalid_manifest": "services_list.yaml",
        "stray_in_manifests": "README.md",
        "non_utf8_lists": "lists.yaml",
        "non_utf8_overlay": "services_list.yaml",
        "overlay_dangling_deny": "services_stop.yaml",
        "lists_missing_referenced_list": "lists.yaml",
    }[bad]


def test_lists_only_bundle(tmp_path):
    b = load_policy_bundle(_dir(tmp_path, lists={"critical_services": ["Spooler", "lsass"], **PROCS}))
    assert b.manifests == {} and "spooler" in b.lists.folded("critical_services")


def test_overlay_replaces_shipped_manifest(tmp_path):
    shipped = load_manifests(MANIFEST_ROOT)[KEY]
    assert shipped.risk == "read"
    b = load_policy_bundle(_dir(tmp_path, overlay=_overlay_text(risk="destructive")))
    assert b.lists is shipped_lists()  # no lists.yaml: the shipped lists
    assert set(b.manifests) == {KEY}
    assert local_registry(policy=b).manifest(KEY).risk == "destructive"
    assert local_registry().manifest(KEY).risk == "read"


@pytest.mark.parametrize("bad", ["empty_dir", "empty_manifests", "empty_manifest_dir", "malformed_lists", "unknown_tool_overlay", "stray_file",
                                 "invalid_manifest", "stray_in_manifests", "lists_missing_referenced_list",
                                 "non_utf8_lists", "non_utf8_overlay", "overlay_dangling_deny"])
def test_bad_policy_dir_refused_naming_path(tmp_path, bad):
    with pytest.raises(PolicyError, match=_expected_path(bad)):
        load_policy_bundle(_bad(tmp_path, bad))


def test_stray_directory_in_manifests_refused(tmp_path):
    root = _dir(tmp_path, overlay=_overlay_text())
    (root / "manifests" / "windows_admin_mcp" / "sub").mkdir()
    with pytest.raises(PolicyError, match="sub"):
        load_policy_bundle(root)


def test_bundle_changes_the_hashes(tmp_path):
    b = load_policy_bundle(_dir(tmp_path, lists={"critical_services": ["Spooler"], **PROCS}, overlay=_overlay_text(risk="write")))
    base, merged = local_registry(), local_registry(policy=b)
    assert merged.lists.hash() != base.lists.hash() and merged.bundle_hash() != base.bundle_hash()


def test_policy_lists_load_error_names_file(tmp_path):
    p = tmp_path / "x.yaml"
    p.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(PolicyError, match=re.escape(p.name)):
        PolicyLists.load(p)


def test_shipped_policy_hashes_unchanged():
    assert local_registry().lists.hash() == SHIPPED_LISTS_HASH
    assert shipped_lists().hash() == SHIPPED_LISTS_HASH


def test_bundle_is_a_value_type():
    assert PolicyBundle(PolicyLists({"a": ("b",)}), {}).lists.folded("a") == {"b"}


def test_policy_lists_are_frozen_copies():
    src = {"a": ["x"]}
    pl = PolicyLists(src)
    src["b"] = ()
    assert "b" not in pl.lists
    with pytest.raises(TypeError):
        pl.lists["c"] = ()  # type: ignore[index]


def test_policy_dir_accepts_rules_yaml(tmp_path):
    root = tmp_path / "policy"
    _write(root / "rules.yaml", "version: 1\nrules:\n  - {id: R-x, when: {risk: read}, then: deny}\n")
    b = load_policy_bundle(root)
    assert [r.id for r in b.rules.rules] == ["R-x"] and b.lists is shipped_lists()
    assert [r.id for r in local_registry(policy=b).rules.rules] == ["R-x"]
    _write(root / "stray.txt", "x")
    with pytest.raises(PolicyError, match="stray.txt"):
        load_policy_bundle(root)


def test_policy_dir_rules_must_resolve_against_its_lists(tmp_path):
    root = _dir(tmp_path, lists={"other": ["a"]})
    with pytest.raises(PolicyError, match="lists.yaml"):
        load_policy_bundle(root)  # shipped rules name critical_services
    _write(root / "rules.yaml", "version: 1\nrules:\n  - {id: R, when: {arg: {n: {in_list: nope}}}, then: deny}\n")
    with pytest.raises(PolicyError, match="rules.yaml"):
        load_policy_bundle(root)


def test_lists_without_critical_processes_refused(tmp_path):
    with pytest.raises(PolicyError, match="processes_kill deny_resolved_names '@lists/critical_processes' names no known list"):
        load_policy_bundle(_dir(tmp_path, lists={"critical_services": ["Spooler"]}))

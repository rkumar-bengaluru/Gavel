import json

import pytest
from pydantic import ValidationError

from gavel.core.canon import sha256_hex
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ManifestError, ServerPin, ToolManifest, load_manifests

BASE = {"tool": "t", "server": "s", "category": "c", "model_visible": True, "risk": "read"}


def write(root, server_dir, tool, body, fname=None):
    d = root / server_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{fname or tool}.yaml").write_text(body, encoding="utf-8")


def yaml_of(**over):
    return "\n".join(f"{k}: {json.dumps(v)}" for k, v in {**BASE, **over}.items()) + "\n"


def test_manifest_rejects_unknown_field():
    with pytest.raises(ValidationError):
        ToolManifest(**BASE, surprise=1)
    with pytest.raises(ValidationError):
        ToolManifest(**{**BASE, "risk": "spicy"})
    with pytest.raises(ValidationError):  # category is required
        ToolManifest(**{k: v for k, v in BASE.items() if k != "category"})


def test_manifest_is_frozen_with_defaults():
    m = ToolManifest(**BASE, server_pin={"package": "p", "commit": "abc"})
    assert m.server_pin == ServerPin(package="p", commit="abc")
    assert m.native_gate == "none" and m.args_policy == {} and m.reversibility is None
    with pytest.raises(ValidationError):
        m.risk = "write"


def test_manifest_hash_is_sha_of_model_dump():
    m = ToolManifest(**BASE)
    assert m.hash() == sha256_hex(m.model_dump(mode="json"))
    assert m.hash() != ToolManifest(**{**BASE, "risk": "write"}).hash()


def test_load_manifests_keys_by_server_and_tool(tmp_path):
    write(tmp_path, "srv-a", "t", yaml_of(server="a"))
    write(tmp_path, "srv-b", "t", yaml_of(server="b"))
    write(tmp_path, "srv-b", "u", yaml_of(server="b", tool="u", risk="destructive", reversibility="inverse_op"))
    got = load_manifests(tmp_path)
    assert sorted(got) == [("a", "t"), ("b", "t"), ("b", "u")]
    assert got[("b", "u")].reversibility == "inverse_op"


def test_load_manifests_duplicate_key_raises(tmp_path):
    write(tmp_path, "one", "t", yaml_of())
    write(tmp_path, "two", "t", yaml_of())
    with pytest.raises(ManifestError, match="duplicate"):
        load_manifests(tmp_path)


def test_load_manifests_tool_must_match_file_stem(tmp_path):
    write(tmp_path, "one", "t", yaml_of(tool="other"), fname="t")
    with pytest.raises(ManifestError, match="stem"):
        load_manifests(tmp_path)


def test_load_manifests_bad_file_names_the_path(tmp_path):
    write(tmp_path, "one", "t", yaml_of(surprise=1))
    with pytest.raises(ManifestError, match=r"t\.yaml"):
        load_manifests(tmp_path)


def test_shipped_toy_manifest_loads():
    got = load_manifests(MANIFEST_ROOT)
    m = got[("toy", "word_count")]
    assert (m.risk, m.model_visible, m.category) == ("read", True, "text")


def test_manifest_yaml_is_strict_about_types(tmp_path):
    for bad in ('model_visible: "false"', "model_visible: 0", "model_visible: yes_please"):
        write(tmp_path, "one", "t", yaml_of().replace("model_visible: true", bad))
        with pytest.raises(ManifestError):
            load_manifests(tmp_path)
    write(tmp_path, "one", "t", yaml_of() + "server_pin:\n  package: p\n  commit: c\n")
    assert load_manifests(tmp_path)[("s", "t")].server_pin == ServerPin(package="p", commit="c")
    with pytest.raises(ValidationError):
        ToolManifest(**{**BASE, "model_visible": "false"})


def test_manifest_yaml_duplicate_mapping_key_rejected(tmp_path):
    write(tmp_path, "one", "t", yaml_of() + "risk: destructive\n")
    with pytest.raises(ManifestError, match=r"t\.yaml.*risk"):
        load_manifests(tmp_path)


def test_manifest_yaml_unhashable_key_is_manifest_error(tmp_path):
    """A complex (unhashable) mapping key is a ManifestError naming the file, never a bare TypeError."""
    write(tmp_path, "one", "t", yaml_of() + "? [a, b]\n: 1\n")
    with pytest.raises(ManifestError, match=r"t\.yaml"):
        load_manifests(tmp_path)

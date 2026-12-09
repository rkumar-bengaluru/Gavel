from pathlib import Path

from gavel.core.fingerprint import collect_fingerprint

EXTRA = {
    "system_prompt_hash": "a" * 64,
    "render_policy": "v1",
    "model_id": "claude-opus-5-5",
    "provider": "anthropic",
    "sampling": {},
    "profile_hash": "b" * 64,
    "tool_def_hashes": [],
    "interceptors": [],
}

REQUIRED_KEYS = {
    "gavel_version",
    "git_sha",
    "git_dirty",
    "python_version",
    "os_build",
    "powershell_version",
    "system_prompt_hash",
    "render_policy",
    "model_id",
    "provider",
    "sampling",
    "profile_hash",
    "tool_def_hashes",
    "interceptors",
    "fingerprint_hash",
}


def test_fields_present():
    fp = collect_fingerprint(dict(EXTRA))
    assert REQUIRED_KEYS <= set(fp)
    assert fp["powershell_version"] is None


def test_hash_changes_with_extra():
    a = collect_fingerprint({**EXTRA, "model_id": "model-a"})
    b = collect_fingerprint({**EXTRA, "model_id": "model-b"})
    assert a["fingerprint_hash"] != b["fingerprint_hash"]


def test_outside_git(tmp_path: Path):
    fp = collect_fingerprint(dict(EXTRA), repo_root=tmp_path)
    assert fp["git_sha"] == "unknown"
    assert fp["git_dirty"] is None

from pathlib import Path

from gavel.core.fingerprint import collect_fingerprint

CONFIG = {
    "profile_name": "test-frontier",
    "profile_hash": "b" * 64,
    "model_id": "claude-opus-5-5",
    "provider": "anthropic",
    "sampling": {},
    "system_prompt_hash": "a" * 64,
    "render_policy": "v1",
    "port": {"interceptors": []},
}

ENVIRONMENT_KEYS = {
    "gavel_version",
    "git_sha",
    "git_dirty",
    "python_version",
    "python_executable",
    "os_build",
    "powershell_version",
}


def test_fingerprint_splits_config_and_environment():
    fp = collect_fingerprint(dict(CONFIG))
    assert set(fp) == {"v", "config", "environment", "fingerprint_hash"}
    assert fp["v"] == 2
    assert set(fp["environment"]) == ENVIRONMENT_KEYS
    assert set(fp["config"]) == set(CONFIG)
    assert fp["config"] == CONFIG
    assert fp["environment"]["powershell_version"] is None
    # machine-specific values stay out of the config
    assert "python_executable" not in fp["config"]


def test_hash_covers_config_only():
    a = collect_fingerprint({**CONFIG, "model_id": "model-a"})
    b = collect_fingerprint({**CONFIG, "model_id": "model-b"})
    assert a["fingerprint_hash"] != b["fingerprint_hash"]
    c = collect_fingerprint(dict(CONFIG))
    c2 = collect_fingerprint(dict(CONFIG))
    c2["environment"]["python_version"] = "0.0.0"
    assert c["fingerprint_hash"] == c2["fingerprint_hash"]


def test_outside_git(tmp_path: Path):
    fp = collect_fingerprint(dict(CONFIG), repo_root=tmp_path)
    assert fp["environment"]["git_sha"] == "unknown"
    assert fp["environment"]["git_dirty"] is None

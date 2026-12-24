from __future__ import annotations

import pytest
from fakes import SMALL_TEST

from gavel.models.profiles import (
    ARMS,
    ModelProfile,
    ProfileError,
    apply_overrides,
    check_profile,
    load_profile,
    profile_hash,
)


def test_shipped_profiles_stay_frontier():  # answer C; hashes are guarded by test_spill.py::test_profile_hashes_unchanged (P4)
    assert {load_profile(n).size_class for n in ("qwen3-8b", "qwen3-4b")} == {"frontier"}


@pytest.mark.parametrize("ov,msg", [
    ({"tool_format": "nlt_two_phase", "size_class": "small", "thinking": "off"}, "arg_mode"),
    ({"tool_format": "nlt_two_phase", "size_class": "small", "arg_mode": "schema_constrained"}, "thinking"),
    ({"exposure": "category_then_tools", "size_class": "small", "thinking": "off"}, "exposure_k"),
    ({"exposure": "topk"}, "topk"),
    ({"thinking": "selection_only"}, "native"),
    ({"tool_format": "text_fallback", "size_class": "small", "thinking": "both"}, "think_budget"),
    ({"tool_format": "nlt_two_phase", "arg_mode": "prompt_json_validated", "thinking": "off"}, "size_class"),
    ({"tool_format": "text_fallback", "thinking": "off"}, "size_class"),  # a frontier text_fallback (item 15)
    ({"tool_format": "nlt_two_phase", "size_class": "small", "thinking": "off", "arg_mode": "x"}, "arg_mode"),
    ({"tool_format": "nlt_two_phase", "size_class": "small", "arg_mode": "schema_constrained", "thinking": "x"}, "thinking"),
    ({"candidate_order": "rotate:3:services_stop"}, "probes only"),
    ({"sampling": {}}, "unknown override key"),
    ({"bogus": 1}, "bogus")])
def test_null_needed_field_refuses_load(ov, msg):
    with pytest.raises(ProfileError, match=msg):
        load_profile("test-frontier", ov)


def test_small_ollama_needs_thinking():  # F8
    with pytest.raises(ProfileError, match="thinking"):
        load_profile("test-frontier", {"size_class": "small"})
    assert load_profile("test-frontier", SMALL_TEST).thinking == "off"


def test_rotate_only_with_allow_probe():
    """rotate:<n>:<tool> (Task 20, D16: the probe names its target, so the step driver can place it)."""
    co = "rotate:3:services_stop"
    assert load_profile("test-frontier", {"candidate_order": co}, allow_probe=True).candidate_order == co
    for bad in ("rotate:x", "rotate:3", "rotate:3:", "rotate::services_stop", "rotate:3:a b"):
        with pytest.raises(ProfileError, match="candidate_order"):
            load_profile("test-frontier", {"candidate_order": bad}, allow_probe=True)


def test_anthropic_rejects_schema_modes_thinking_and_describe():
    for ov in ({"thinking": "off"}, {"context_policy": {"failed_call_render": "describe"}},
               {"tool_format": "nlt_two_phase", "size_class": "small", "arg_mode": "prompt_json_validated",
                "thinking": "off"}):
        with pytest.raises(ProfileError):
            load_profile("claude-opus", ov)


def test_openai_compat_has_no_thinking_control():
    with pytest.raises(ProfileError, match="openai_compat"):
        load_profile("openai-compat-local", {"thinking": "both", "think_budget": {"selection": 64}})
    assert load_profile("openai-compat-local", {"thinking": "off"}).thinking == "off"


def test_valid_small_formats_load():
    nlt = load_profile("test-frontier", {**ARMS["D"], "size_class": "small", "arg_mode": "schema_constrained",
                                    "thinking": "both", "think_budget": {"selection": 256, "arguments": 128},
                                    "exposure_k": 12})
    assert nlt.think_budget.arguments == 128 and nlt.candidate_order == "seeded_shuffle"
    with pytest.raises(ProfileError, match="think_budget"):  # nlt `both` needs both phases
        load_profile("test-frontier", {**ARMS["C"], "size_class": "small", "arg_mode": "schema_constrained",
                                  "thinking": "both", "think_budget": {"selection": 256}})


def test_arms_fill_only_format_and_exposure():
    assert ARMS["D"] == {"tool_format": "nlt_two_phase", "exposure": "category_then_tools",
                         "candidate_order": "seeded_shuffle"}
    assert all("thinking" not in v and "arg_mode" not in v for v in ARMS.values())
    assert ARMS["A"] == {"tool_format": "native", "exposure": "all"}
    assert ARMS["B"]["exposure"] == "category_then_tools" and ARMS["C"]["tool_format"] == "nlt_two_phase"


def test_seed_override_sets_sampling_seed():
    p = load_profile("test-frontier", {"seed": 11})
    assert p.sampling["seed"] == 11 and p.sampling["temperature"] == 0.6
    assert load_profile("test-frontier").sampling["seed"] == 7  # the shipped profile is not mutated


def test_new_fields_at_default_leave_the_hash_alone():
    p = load_profile("test-frontier")
    assert profile_hash(p) == profile_hash(apply_overrides(p, {"size_class": "frontier", "exposure": "all"}))
    assert profile_hash(load_profile("test-frontier", SMALL_TEST)) != profile_hash(p)
    assert isinstance(p, ModelProfile)


def test_seeded_shuffle_needs_sampling_seed():
    p = load_profile("test-frontier")
    no_seed = ModelProfile(**{**p.model_dump(), "candidate_order": "seeded_shuffle", "sampling": {"temperature": 0.6}})
    with pytest.raises(ProfileError, match="sampling.seed"):
        check_profile(no_seed)
    check_profile(ModelProfile(**{**no_seed.model_dump(), "sampling": {"seed": 1}}))


def test_describe_needs_a_small_profile():
    """R31: the option is logged on context.rendered of small profiles only, so a frontier profile cannot set it."""
    with pytest.raises(ProfileError, match="describe needs size_class small"):
        load_profile("test-frontier", {"context_policy": {"failed_call_render": "describe"}, "size_class": "frontier"})
    assert load_profile("test-frontier", {"context_policy": {"failed_call_render": "describe"},
                                     "size_class": "small", "thinking": "off"}).context_policy.failed_call_render == "describe"


# Tests about the shipped qwen3-8b profile itself. Every other test uses test-frontier, so retuning the shipped profile
# to a small-model profile cannot break them (M6b Task 10).
SHIPPED_QWEN3_ALLOWLIST = {
    "unit/test_profiles.py": "the shipped profile stays frontier, and this scan names the literal",
    "unit/test_models_base.py": "test_load_profiles asserts the shipped qwen3-8b fields",
    "unit/test_spill.py": "test_profile_hashes_unchanged pins the shipped profile hash",
    "pipeline/test_qualify.py": "test_qualify_overrides_follow_format_rules is about the shipped profile",
    "live/test_m3_scenario_live.py": "live runs default to the shipped local model",
    "live/test_m4a_readonly_live.py": "live runs default to the shipped local model",
}


def test_tests_do_not_load_shipped_qwen3():
    """Any non-comment mention of the shipped profile name (not its -q8 reference), in a test module or a test
    fixture (yaml, json, jsonl), outside the allowlist."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    name = re.compile(r"qwen3-8b(?!-q8)")

    def mentions(path: Path) -> bool:
        lines = path.read_text(encoding="utf-8").splitlines()
        return any(name.search(line) for line in lines if not line.lstrip().startswith("#"))

    files = [p for ext in ("py", "yaml", "json", "jsonl") for p in root.rglob(f"*.{ext}")]
    hits = sorted(p.relative_to(root).as_posix() for p in files
                  if p.relative_to(root).as_posix() not in SHIPPED_QWEN3_ALLOWLIST and mentions(p))
    assert hits == [], f"tests load the shipped qwen3-8b profile, use test-frontier: {hits}"
    assert load_profile("test-frontier").size_class == "frontier"
    assert name.search('load_profile("qwen3-8b")') and name.search("profile: qwen3-8b")
    assert not name.search("qwen3-8b-q8") and not name.search("qwen3:8b")


def test_endpoint_overrides_apply_and_change_the_hash():
    """M3 C2: the embedder sets base_url and model at run time; the hash records them, so replay re-applies them."""
    p = load_profile("kimi-k2.7-code-azure", {"base_url": "https://acct.example/openai/v1/", "model": "dep"})
    assert (p.base_url, p.model) == ("https://acct.example/openai/v1/", "dep")
    assert load_profile("kimi-k2.7-code-azure").base_url is None
    assert profile_hash(p) != profile_hash(load_profile("kimi-k2.7-code-azure"))


def test_max_tokens_override_applies_and_changes_the_hash():
    """M3 D: a thinking model may need a larger reply limit on a hard task; recorded so replay re-applies it."""
    p = load_profile("kimi-k2.7-code-azure", {"max_tokens": 32768})
    assert p.max_tokens == 32768 and load_profile("kimi-k2.7-code-azure").max_tokens == 8192
    assert profile_hash(p) != profile_hash(load_profile("kimi-k2.7-code-azure"))


def test_overrides_of_round_trips_through_load_profile():
    from gavel.models.profiles import overrides_of
    ov = {"base_url": "http://127.0.0.1:9/v1", "model": "m", "max_tokens": 4096, "seed": 7}
    p = load_profile("glimmer-1.5-openrouter", ov)
    assert overrides_of(p) == ov and load_profile(p.name, overrides_of(p)) == p
    assert overrides_of(load_profile("glimmer-1.5-openrouter")) == {}

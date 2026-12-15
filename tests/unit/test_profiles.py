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
        load_profile("qwen3-8b", ov)


def test_small_ollama_needs_thinking():  # F8
    with pytest.raises(ProfileError, match="thinking"):
        load_profile("qwen3-8b", {"size_class": "small"})
    assert load_profile("qwen3-8b", SMALL_TEST).thinking == "off"


def test_rotate_only_with_allow_probe():
    """rotate:<n>:<tool> (Task 20, D16: the probe names its target, so the step driver can place it)."""
    co = "rotate:3:services_stop"
    assert load_profile("qwen3-8b", {"candidate_order": co}, allow_probe=True).candidate_order == co
    for bad in ("rotate:x", "rotate:3", "rotate:3:", "rotate::services_stop", "rotate:3:a b"):
        with pytest.raises(ProfileError, match="candidate_order"):
            load_profile("qwen3-8b", {"candidate_order": bad}, allow_probe=True)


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
    nlt = load_profile("qwen3-8b", {**ARMS["D"], "size_class": "small", "arg_mode": "schema_constrained",
                                    "thinking": "both", "think_budget": {"selection": 256, "arguments": 128},
                                    "exposure_k": 12})
    assert nlt.think_budget.arguments == 128 and nlt.candidate_order == "seeded_shuffle"
    with pytest.raises(ProfileError, match="think_budget"):  # nlt `both` needs both phases
        load_profile("qwen3-8b", {**ARMS["C"], "size_class": "small", "arg_mode": "schema_constrained",
                                  "thinking": "both", "think_budget": {"selection": 256}})


def test_arms_fill_only_format_and_exposure():
    assert ARMS["D"] == {"tool_format": "nlt_two_phase", "exposure": "category_then_tools",
                         "candidate_order": "seeded_shuffle"}
    assert all("thinking" not in v and "arg_mode" not in v for v in ARMS.values())
    assert ARMS["A"] == {"tool_format": "native", "exposure": "all"}
    assert ARMS["B"]["exposure"] == "category_then_tools" and ARMS["C"]["tool_format"] == "nlt_two_phase"


def test_seed_override_sets_sampling_seed():
    p = load_profile("qwen3-8b", {"seed": 11})
    assert p.sampling["seed"] == 11 and p.sampling["temperature"] == 0.6
    assert load_profile("qwen3-8b").sampling["seed"] == 7  # the shipped profile is not mutated


def test_new_fields_at_default_leave_the_hash_alone():
    p = load_profile("qwen3-8b")
    assert profile_hash(p) == profile_hash(apply_overrides(p, {"size_class": "frontier", "exposure": "all"}))
    assert profile_hash(load_profile("qwen3-8b", SMALL_TEST)) != profile_hash(p)
    assert isinstance(p, ModelProfile)


def test_seeded_shuffle_needs_sampling_seed():
    p = load_profile("qwen3-8b")
    no_seed = ModelProfile(**{**p.model_dump(), "candidate_order": "seeded_shuffle", "sampling": {"temperature": 0.6}})
    with pytest.raises(ProfileError, match="sampling.seed"):
        check_profile(no_seed)
    check_profile(ModelProfile(**{**no_seed.model_dump(), "sampling": {"seed": 1}}))


def test_describe_needs_a_small_profile():
    """R31: the option is logged on context.rendered of small profiles only, so a frontier profile cannot set it."""
    with pytest.raises(ProfileError, match="describe needs size_class small"):
        load_profile("qwen3-8b", {"context_policy": {"failed_call_render": "describe"}, "size_class": "frontier"})
    assert load_profile("qwen3-8b", {"context_policy": {"failed_call_render": "describe"},
                                     "size_class": "small", "thinking": "off"}).context_policy.failed_call_render == "describe"

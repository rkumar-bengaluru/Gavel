from __future__ import annotations

import re
from collections.abc import Mapping
from importlib import resources
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gavel.core.canon import sha256_hex


class ProfileError(ValueError):
    """A profile that cannot be loaded: fail closed, no silent default (design 7.1)."""


class ThinkBudget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    selection: int | None = Field(default=None, gt=0)
    arguments: int | None = Field(default=None, gt=0)


class ContextPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    failed_call_render: Literal["echo", "describe"] = "echo"


class ModelProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    provider: Literal["ollama", "openai_compat", "anthropic"]
    model: str
    base_url: str | None = None
    sampling: dict
    max_tokens: int
    num_ctx: int | None = None
    token_budget: int
    tool_format: Literal["native", "nlt_two_phase", "text_fallback"] = "native"
    fallbacks: str | None = None
    # Spill (M4a C10): None means the defaults (gavel/core/render.py: 2000 tokens, 20 preview lines).
    spill_tokens: int | None = Field(default=None, gt=0)
    preview_lines: int | None = Field(default=None, gt=0)
    # Schema v2 (M6a D3): a field at its default leaves the profile hash as it was.
    size_class: Literal["small", "frontier"] = "frontier"
    exposure: Literal["all", "category_then_tools"] = "all"
    exposure_k: int | None = Field(default=None, ge=1, le=64)
    candidate_order: str = "fixed"
    arg_mode: Literal["schema_constrained", "prompt_json_validated", "think_then_constrain"] | None = None
    arg_context: Literal["full", "minimal"] = "full"
    thinking: Literal["off", "selection_only", "both"] | None = None
    think_budget: ThinkBudget | None = None
    context_policy: ContextPolicy = ContextPolicy()


# Dropped from the hash while at their default (the first two were added after M3c, the rest at M6a).
_DEFAULTS: dict[str, Any] = {
    "spill_tokens": None, "preview_lines": None, "size_class": "frontier", "exposure": "all", "exposure_k": None,
    "candidate_order": "fixed", "arg_mode": None, "arg_context": "full", "thinking": None, "think_budget": None,
    "context_policy": {"failed_call_render": "echo"},
}
# base_url and model (M3 C2): the embedder's endpoint and deployment, known only at run time; recorded like any override.
# max_tokens (M3 D): a thinking model can need more room than the shipped profile gives on a hard task.
_OVERRIDE_KEYS = frozenset(_DEFAULTS) - {"spill_tokens", "preview_lines"} | {"tool_format", "seed", "base_url", "model",
                                                                         "max_tokens"}
# rotate:<n>:<tool> (qualify's position probe, D16): the target tool (its canonical name) at 0-based position n
ROTATE = re.compile(r"rotate:([0-9]+):([A-Za-z0-9_]+)")
_SCHEMA_MODES = ("schema_constrained", "think_then_constrain")

# The 2x2 cells' format and exposure (design 7.3). Never sets `thinking`: every bench arm must (Task 19).
ARMS: dict[str, dict[str, str]] = {
    "A": {"tool_format": "native", "exposure": "all"},
    "B": {"tool_format": "native", "exposure": "category_then_tools"},
    "C": {"tool_format": "nlt_two_phase", "exposure": "all", "candidate_order": "seeded_shuffle"},
    "D": {"tool_format": "nlt_two_phase", "exposure": "category_then_tools", "candidate_order": "seeded_shuffle"},
}


def _need(ok: bool, name: str, msg: str) -> None:
    if not ok:
        raise ProfileError(f"profile {name}: {msg}")


def _check_format(p: ModelProfile) -> None:
    n, f, t = p.name, p.tool_format, p.thinking
    if f == "native":
        _need(p.arg_mode is None, n, "native format needs arg_mode null")
        _need(p.arg_context == "full", n, "native format needs arg_context full")
        _need(t != "selection_only", n, "thinking selection_only has no meaning on native (one call)")
        return
    if f == "nlt_two_phase":
        _need(p.arg_mode is not None, n, "nlt_two_phase needs arg_mode (null refuses to load)")
        _need(t is not None, n, "nlt_two_phase needs thinking (null refuses to load)")
    else:
        _need(t in ("off", "both"), n, "text_fallback needs thinking off or both")
        _need(p.arg_mode is None, n, "text_fallback needs arg_mode null")
        _need(p.arg_context == "full", n, "text_fallback needs arg_context full")
    _need(p.size_class == "small", n, f"{f} needs size_class small")


def check_profile(p: ModelProfile, *, allow_probe: bool = False) -> None:
    """Refuse a profile whose fields its format, provider or exposure cannot run with (D3). Raises ProfileError."""
    n = p.name
    co = p.candidate_order
    _need(co in ("fixed", "seeded_shuffle") or ROTATE.fullmatch(co) is not None, n,
          f"candidate_order {co!r} is not fixed, seeded_shuffle or rotate:<n>:<tool>")
    _need(allow_probe or not co.startswith("rotate"), n, "candidate_order rotate:<n>:<tool> is for probes only")
    _need(co != "seeded_shuffle" or "seed" in p.sampling, n, "candidate_order seeded_shuffle needs sampling.seed")
    _check_format(p)
    _need(p.provider != "ollama" or p.size_class != "small" or p.thinking is not None, n,
          "size_class small on ollama needs thinking (Ollama thinks, uncapped, when it is omitted)")
    _need(p.exposure != "category_then_tools" or (p.exposure_k is not None and p.size_class == "small"), n,
          "exposure category_then_tools needs exposure_k and size_class small")
    if p.thinking in ("selection_only", "both"):
        tb = p.think_budget
        phases = ["selection"] + (["arguments"] if p.tool_format == "nlt_two_phase" and p.thinking == "both" else [])
        _need(tb is not None and all(getattr(tb, ph) is not None for ph in phases), n,
              f"thinking {p.thinking} needs think_budget with {' and '.join(phases)}")
    _need(p.size_class == "small" or p.context_policy.failed_call_render == "echo", n,
          "failed_call_render describe needs size_class small")  # R31: the option is logged on small profiles only
    if p.provider == "anthropic":
        _need(p.tool_format == "native" and p.thinking is None and p.context_policy.failed_call_render == "echo",
              n, "anthropic is native, thinking null, failed_call_render echo only")
    if p.provider == "openai_compat":
        _need(p.thinking in (None, "off"), n, "openai_compat has no thinking control (null or off)")
    _need(p.arg_mode not in _SCHEMA_MODES or p.provider in ("ollama", "openai_compat"), n,
          f"arg_mode {p.arg_mode} needs provider ollama or openai_compat")


def apply_overrides(p: ModelProfile, overrides: Mapping[str, Any]) -> ModelProfile:
    """p with the overrides applied (not checked: load_profile checks). `seed` sets sampling.seed."""
    bad = sorted(k for k in overrides if k not in _OVERRIDE_KEYS)
    if bad:
        raise ProfileError(f"profile {p.name}: unknown override key(s) {bad}")
    d = p.model_dump()
    d.update({k: v for k, v in overrides.items() if k != "seed"})
    if "seed" in overrides:
        d["sampling"] = {**d["sampling"], "seed": overrides["seed"]}
    try:
        return ModelProfile(**d)
    except ValidationError as exc:  # the offending value is in each error's input
        why = "; ".join(f"{'.'.join(map(str, e['loc']))}={e.get('input')!r}: {e['msg']}" for e in exc.errors())
        raise ProfileError(f"profile {p.name}: {why}") from exc


def load_profile(name: str, overrides: Mapping[str, Any] | None = None, *, allow_probe: bool = False) -> ModelProfile:
    text = resources.files("gavel.profiles").joinpath(f"{name}.yaml").read_text(encoding="utf-8")
    try:
        p = ModelProfile(**yaml.safe_load(text))
    except ValidationError as exc:
        raise ProfileError(f"profile {name}: {exc}") from exc
    p = apply_overrides(p, overrides or {})
    check_profile(p, allow_probe=allow_probe)
    return p


def overrides_of(p: ModelProfile) -> dict[str, Any]:
    """The overrides that turn p's shipped profile into p: what a RunSpec records so replay rebuilds p exactly
    (load_profile(p.name, overrides_of(p)) == p). Moved down from Admin's gavelport (M3 D)."""
    shipped = load_profile(p.name)
    out = {k: getattr(p, k) for k in sorted(_OVERRIDE_KEYS - {"seed"}) if getattr(p, k) != getattr(shipped, k)}
    if p.sampling.get("seed") != shipped.sampling.get("seed"):
        out["seed"] = p.sampling.get("seed")
    return out


def profile_hash(p: ModelProfile) -> str:
    """sha256 of the profile; a field added after M3c whose value is its default is left out, so a shipped profile
    hashes as it did at M3c."""
    d = p.model_dump(mode="json")
    return sha256_hex({k: v for k, v in d.items() if not (k in _DEFAULTS and v == _DEFAULTS[k])})

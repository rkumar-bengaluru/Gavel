from __future__ import annotations

from importlib import resources
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from gavel.core.canon import sha256_hex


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
    tool_format: Literal["native"] = "native"
    fallbacks: str | None = None
    # Spill (M4a C10): None means the defaults (gavel/core/render.py: 2000 tokens, 20 preview lines).
    spill_tokens: int | None = Field(default=None, gt=0)
    preview_lines: int | None = Field(default=None, gt=0)


_DROPPED_WHEN_NONE = ("spill_tokens", "preview_lines")  # added after M3c: unset, they leave the hash as it was


def load_profile(name: str) -> ModelProfile:
    text = resources.files("gavel.profiles").joinpath(f"{name}.yaml").read_text(encoding="utf-8")
    return ModelProfile(**yaml.safe_load(text))


def profile_hash(p: ModelProfile) -> str:
    """sha256 of the profile; a field added after M3c whose value is None is left out, so a shipped profile hashes
    as it did at M3c."""
    d = p.model_dump(mode="json")
    return sha256_hex({k: v for k, v in d.items() if not (k in _DROPPED_WHEN_NONE and v is None)})

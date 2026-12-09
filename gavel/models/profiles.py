from __future__ import annotations

from importlib import resources
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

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


def load_profile(name: str) -> ModelProfile:
    text = resources.files("gavel.profiles").joinpath(f"{name}.yaml").read_text(encoding="utf-8")
    return ModelProfile(**yaml.safe_load(text))


def profile_hash(p: ModelProfile) -> str:
    return sha256_hex(p.model_dump(mode="json"))

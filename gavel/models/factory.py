"""Build a model adapter from a profile. Each adapter owns its own HTTP client."""

from __future__ import annotations

from gavel.models.base import ModelAdapter
from gavel.models.profiles import ModelProfile


def make_adapter(profile: ModelProfile) -> ModelAdapter:
    if profile.provider == "ollama":
        from gavel.models.ollama_native import OllamaNative

        return OllamaNative(profile)
    if profile.provider == "openai_compat":
        from gavel.models.openai_compat import OpenAICompat

        return OpenAICompat(profile)
    if profile.provider == "anthropic":
        from gavel.models.anthropic import AnthropicAdapter

        return AnthropicAdapter(profile)
    raise ValueError(f"unknown provider: {profile.provider}")

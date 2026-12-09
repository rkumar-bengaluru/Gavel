"""Toy tool used in M0-M2; changes no real state."""

from __future__ import annotations

from gavel.models.base import ToolSpec

WORD_COUNT = ToolSpec(
    name="word_count",
    description="Count the whitespace-separated words in a piece of text.",
    input_schema={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
)


def word_count(args: dict) -> dict:
    return {"words": len(args["text"].split())}

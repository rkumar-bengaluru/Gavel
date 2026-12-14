"""The phases of a small-profile step (M6 D7-D9): how a phase answer was read, where each phase prompt sits and which
tools each phase carries (PHASE_LAYOUT), and the prompt files.

The prompt files are resources under gavel/prompts/phases/v1/, read with importlib.resources as render reads the system
prompt, so gavel.core never imports gavel.prompts (P12). PHASE_LAYOUT and every prompt file are hashed into the
fingerprint's `phase_prompts_hash` (small profiles only, P2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib import resources
from typing import Literal

from gavel.core.canon import sha256_bytes, sha256_hex

# How a phase answer was read (D7): only the expected tokens (`strict`), found in other text (`recovered`), or not
# found at all (`failed`).
ParseStatus = Literal["strict", "recovered", "failed"]

PROMPTS = resources.files("gavel.prompts.phases.v1")

# Where each phase prompt sits and which tools the phase's request carries (D8, Owner question 10). Every phase request
# is the rendered history (the steps before this one) plus, when `prompt` names a file, that prompt as one trailing
# `user` message. `tools`: `none` (tools=()) or `core_then_exposure` (the core block in CORE_BLOCK order, then the
# step's exposure sorted by name; never shuffled, for the prefix cache).
PHASE_LAYOUT: Mapping[str, Mapping[str, str]] = {
    "category": {"prompt": "category.md", "position": "trailing_user", "tools": "none"},
    "single": {"prompt": "", "position": "none", "tools": "core_then_exposure"},
}


def phase_prompt(name: str) -> str:
    """A prompt file of gavel/prompts/phases/v1/, as UTF-8 text."""
    return PROMPTS.joinpath(name).read_bytes().decode("utf-8")


def category_prompt(categories: Sequence[str]) -> str:
    """The category phase's prompt: category.md with `{categories}` replaced by one `- name` line per category, in
    the given order."""
    return phase_prompt(PHASE_LAYOUT["category"]["prompt"]).replace(
        "{categories}", "\n".join(f"- {c}" for c in categories))


def prompts_hash() -> str:
    """sha256(JCS) of PHASE_LAYOUT and the sha256 of every prompt file (*.md, by name): the fingerprint's
    `phase_prompts_hash`, so a changed prompt or layout is a different run setting."""
    files = sorted((t.name, sha256_bytes(t.read_bytes())) for t in PROMPTS.iterdir() if t.name.endswith(".md"))
    return sha256_hex({"layout": {k: dict(v) for k, v in PHASE_LAYOUT.items()}, "prompts": dict(files)})

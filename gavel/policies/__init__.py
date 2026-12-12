"""Named policy lists (design 10.1): the data behind `args_policy.<arg>.deny: "@lists/<name>"`."""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml

from gavel.core.canon import sha256_hex

LISTS_PATH = Path(__file__).with_name("lists.yaml")
LIST_REF_PREFIX = "@lists/"


class PolicyError(Exception):
    """The policy data is unusable (fail closed): a deny names a list that does not exist."""


@cache
def _load() -> dict[str, tuple[str, ...]]:
    raw = yaml.safe_load(LISTS_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, list) and all(isinstance(m, str) for m in v) for k, v in raw.items()
    ):
        raise PolicyError(f"{LISTS_PATH.name} must map list names to lists of strings")
    return {k: tuple(v) for k, v in raw.items()}


def load_lists() -> dict[str, tuple[str, ...]]:
    return dict(_load())


@cache
def folded_list(name: str) -> frozenset[str]:
    """The casefolded members of a list (empty for an unknown name), built once."""
    return frozenset(m.casefold() for m in _load().get(name, ()))


def lists_hash() -> str:
    return sha256_hex({k: list(v) for k, v in sorted(_load().items())})


def list_name(ref: object) -> str | None:
    """`@lists/<name>` -> name; anything else -> None."""
    return ref[len(LIST_REF_PREFIX):] if isinstance(ref, str) and ref.startswith(LIST_REF_PREFIX) else None

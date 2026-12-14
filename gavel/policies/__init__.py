"""Named policy lists (design 10.1): the data behind `args_policy.<arg>.deny: "@lists/<name>"`."""

from __future__ import annotations

from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import MappingProxyType

import yaml

from gavel.core.canon import sha256_hex

LISTS_PATH = Path(__file__).with_name("lists.yaml")
LIST_REF_PREFIX = "@lists/"


class PolicyError(Exception):
    """The policy data is unusable (fail closed): a deny names a list that does not exist."""


class StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a repeated mapping key instead of keeping the last: manifests, rules.yaml and
    lists.yaml all load with it, so a duplicate key never silently overrides policy."""

    def construct_mapping(self, node, deep=False):  # type: ignore[no-untyped-def]
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, Hashable):  # e.g. `? [a, b]`: a YAMLError, never a bare TypeError
                raise yaml.constructor.ConstructorError(None, None, f"unhashable key {key!r}", key_node.start_mark)
            if key in seen:
                raise yaml.YAMLError(f"duplicate key {key!r}")
            seen.add(key)
        return super().construct_mapping(node, deep)


def load_strict(text: str) -> object:
    """yaml.load with StrictLoader (a SafeLoader)."""
    return yaml.load(text, Loader=StrictLoader)


@dataclass(frozen=True, eq=True, unsafe_hash=False)  # eq without hash: unhashable on purpose (it holds a mapping)
class PolicyLists:
    """Named lists of strings (a shipped file or a replacement bundle's `lists.yaml`)."""

    lists: Mapping[str, tuple[str, ...]]
    _folded: dict[str, frozenset[str]] = field(init=False, repr=False, compare=False, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "lists", MappingProxyType({k: tuple(v) for k, v in self.lists.items()}))
        object.__setattr__(self, "_folded", {k: frozenset(m.casefold() for m in v) for k, v in self.lists.items()})

    @classmethod
    def load(cls, path: Path) -> PolicyLists:
        try:
            raw = load_strict(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise PolicyError(f"{path}: {exc}") from exc
        if not isinstance(raw, dict) or not all(
            isinstance(k, str) and isinstance(v, list) and all(isinstance(m, str) for m in v) for k, v in raw.items()
        ):
            raise PolicyError(f"{path}: {Path(path).name} must map list names to lists of strings")
        return cls({k: tuple(v) for k, v in raw.items()})

    def folded(self, name: str) -> frozenset[str]:
        """The casefolded members of a list (empty for an unknown name), built once."""
        return self._folded.get(name, frozenset())

    def hash(self) -> str:
        return sha256_hex({k: list(v) for k, v in sorted(self.lists.items())})


@cache
def shipped_lists() -> PolicyLists:
    return PolicyLists.load(LISTS_PATH)


def list_name(ref: object) -> str | None:
    """`@lists/<name>` -> name; anything else -> None."""
    return ref[len(LIST_REF_PREFIX):] if isinstance(ref, str) and ref.startswith(LIST_REF_PREFIX) else None

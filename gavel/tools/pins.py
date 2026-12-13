"""Pin files: the reviewed definition hash of every tool a server implementation offers (design 10.3).

One file per (server, impl) at gavel/pins/<server>.<impl>.json, shaped
{"server", "impl", "tools": {name: {"hash": sha256(JCS(definition)), "definition": pin payload}}}. The definition is
stored so `gavel tools pin --review` can show a real diff; a stored definition that does not hash to its pin is refused.
`gavel tools pin --review` writes them; the registry is built from them. A missing file pins nothing, so every
tool of that server stays unpinned: hidden from the model and denied by ToolPin.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from gavel.core.canon import sha256_hex
from gavel.tools.manifest import ToolKey
from gavel.tools.registry import ToolDefinition

PIN_ROOT = Path(__file__).resolve().parents[1] / "pins"
_REPIN = "re-pin with gavel tools pin --review"
_FIELDS = {"name", "description", "inputSchema", "annotations"}


class PinError(Exception):
    """A pin file is unreadable or malformed, or the pins do not belong to its server."""


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    """json object hook: a repeated key is an error, never last-one-wins."""
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def has_pins(server: str, impl: str, root: Path | None = None) -> bool:
    return pin_path(server, impl, root).exists()


def pin_path(server: str, impl: str, root: Path | None = None) -> Path:
    return (root or PIN_ROOT) / f"{server}.{impl}.json"


def _load_doc(server: str, impl: str, root: Path | None) -> dict[str, tuple[str, dict]] | None:
    """name -> (hash, definition payload), every entry verified; None when there is no pin file."""
    path = pin_path(server, impl, root)
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError) as exc:
        raise PinError(f"{path}: {exc}") from exc
    if not isinstance(doc, dict) or set(doc) != {"server", "impl", "tools"}:
        raise PinError(f"{path}: expected exactly the keys server, impl, tools")
    if (doc["server"], doc["impl"]) != (server, impl):
        raise PinError(f"{path}: pins for ({doc['server']!r}, {doc['impl']!r}), not ({server!r}, {impl!r})")
    tools = doc["tools"]
    if not isinstance(tools, dict):
        raise PinError(f"{path}: tools must map each tool name to its hash and definition")
    out: dict[str, tuple[str, dict]] = {}
    for name, entry in tools.items():
        if not name:
            raise PinError(f"{path}: empty tool name")
        if isinstance(entry, str):
            raise PinError(f"{path}: {name!r} is hash-only (an M3a pin file); {_REPIN}")
        if not isinstance(entry, dict) or set(entry) != {"hash", "definition"}:
            raise PinError(f"{path}: {name!r} must have exactly the keys hash, definition")
        digest, definition = entry["hash"], entry["definition"]
        if not isinstance(digest, str) or not _is_hash(digest):
            raise PinError(f"{path}: {name!r} hash must be a lowercase sha256 hex digest")
        if not isinstance(definition, dict) or set(definition) != _FIELDS:
            raise PinError(f"{path}: {name!r} definition must have exactly the keys {sorted(_FIELDS)}")
        if definition["name"] != name:
            raise PinError(f"{path}: {name!r} stores a definition named {definition['name']!r}")
        if sha256_hex(definition) != digest:
            raise PinError(f"{path}: {name!r} definition does not match its hash; {_REPIN}")
        out[name] = (digest, definition)
    return out


def _is_hash(text: str) -> bool:
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text)


def load_pins(server: str, impl: str, root: Path | None = None) -> dict[ToolKey, str]:
    loaded = _load_doc(server, impl, root)
    return {(server, name): digest for name, (digest, _) in (loaded or {}).items()}


def load_pinned_definitions(server: str, impl: str, root: Path | None = None) -> dict[ToolKey, ToolDefinition]:
    loaded = _load_doc(server, impl, root)
    return {
        (server, name): ToolDefinition(server, name, d["description"], d["inputSchema"], d["annotations"])
        for name, (_, d) in (loaded or {}).items()
    }


def duplicate_name(defs: Iterable[ToolDefinition]) -> str | None:
    """The first tool name listed twice, in listing order, or None."""
    seen: set[str] = set()
    for d in defs:
        if d.name in seen:
            return d.name
        seen.add(d.name)
    return None


def write_pins(server: str, impl: str, defs: Iterable[ToolDefinition], root: Path | None = None) -> Path:
    """Write the pin file with sorted keys and a trailing newline; returns its path. Two definitions with one
    name are refused (never last-one-wins), before anything is written."""
    defs = list(defs)
    if any(d.server != server for d in defs):
        raise PinError(f"pins for another server than {server!r}: {sorted({d.server for d in defs} - {server})}")
    if (dup := duplicate_name(defs)) is not None:
        raise PinError(f"duplicate tool name from {server}: {dup}")
    path = pin_path(server, impl, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tools = {d.name: {"hash": d.pin_hash(), "definition": d.pin_payload()} for d in defs}
    doc = {"server": server, "impl": impl, "tools": tools}
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path

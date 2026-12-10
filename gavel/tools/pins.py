"""Pin files: the reviewed definition hash of every tool a server implementation offers (design 10.3).

One file per (server, impl) at gavel/pins/<server>.<impl>.json, shaped {"server", "impl", "tools": {name: hash}}.
`gavel tools pin --review` writes them; the registry is built from them. A missing file pins nothing, so every
tool of that server stays unpinned: hidden from the model and denied by ToolPin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from gavel.tools.manifest import ToolKey

PIN_ROOT = Path(__file__).resolve().parents[1] / "pins"
_HASH = re.compile(r"[0-9a-f]{64}")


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


def load_pins(server: str, impl: str, root: Path | None = None) -> dict[ToolKey, str]:
    path = pin_path(server, impl, root)
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError) as exc:
        raise PinError(f"{path}: {exc}") from exc
    if not isinstance(doc, dict) or set(doc) != {"server", "impl", "tools"}:
        raise PinError(f"{path}: expected exactly the keys server, impl, tools")
    if (doc["server"], doc["impl"]) != (server, impl):
        raise PinError(f"{path}: pins for ({doc['server']!r}, {doc['impl']!r}), not ({server!r}, {impl!r})")
    tools = doc["tools"]
    if not isinstance(tools, dict) or not all(
        name and isinstance(h, str) and _HASH.fullmatch(h) for name, h in tools.items()
    ):
        raise PinError(f"{path}: tools must map each non-empty name to a lowercase sha256 hex digest")
    return {(server, name): h for name, h in tools.items()}


def write_pins(server: str, impl: str, pins: dict[ToolKey, str], root: Path | None = None) -> Path:
    """Write the pin file with sorted keys and a trailing newline; returns its path."""
    if any(key[0] != server for key in pins):
        raise PinError(f"pins for another server than {server!r}: {sorted(k for k in pins if k[0] != server)}")
    path = pin_path(server, impl, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"server": server, "impl": impl, "tools": {name: h for (_, name), h in pins.items()}}
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path

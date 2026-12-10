"""Tool manifest: the governance facts about a tool, loaded from one YAML file per tool (design 5.4)."""

from __future__ import annotations

from collections.abc import Hashable
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from gavel.core.canon import sha256_hex

ToolKey = tuple[str, str]  # (server, tool)


class ManifestError(Exception):
    """A manifest file is unreadable, invalid, misnamed or duplicates another."""


class ServerPin(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    package: str
    commit: str


class ToolManifest(BaseModel):
    """Pinned definition hashes live only in pin files (design 10.3), never here."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, protected_namespaces=())

    tool: str
    server: str
    category: str
    model_visible: bool
    risk: Literal["read", "write", "destructive"]
    server_pin: ServerPin | None = None
    reversibility: Literal["snapshot_restore", "inverse_op", "compensate", "irreversible"] | None = None
    idempotent: bool | None = None
    retry_safe: Literal["idempotent", "keyed", "verify_first", "never"] | None = None
    args_policy: dict = {}
    native_gate: Literal["confirm_id", "none"] = "none"
    # Design 5.4 safe-change fields, loosely typed until M3b tightens them.
    preview: dict | list | None = None
    snapshot: dict | list | None = None
    expected_effect: dict | list | None = None
    invariants: dict | list | None = None
    verifier: dict | list | None = None
    settle: dict | list | None = None
    inverse: dict | list | None = None
    recovery_tools: dict | list | None = None
    on_outcome: dict | list | None = None

    def hash(self) -> str:
        return sha256_hex(self.model_dump(mode="json"))


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a repeated mapping key instead of keeping the last."""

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


def load_manifests(root: Path) -> dict[ToolKey, ToolManifest]:
    """Load `<root>/<server-dir>/<tool>.yaml` files, keyed (server, tool)."""
    out: dict[ToolKey, ToolManifest] = {}
    for path in sorted(Path(root).glob("*/*.yaml")):
        try:
            raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
            manifest = ToolManifest.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError) as exc:
            raise ManifestError(f"{path}: {exc}") from exc
        if manifest.tool != path.stem:
            raise ManifestError(f"{path}: tool {manifest.tool!r} does not match the file stem {path.stem!r}")
        key = (manifest.server, manifest.tool)
        if key in out:
            raise ManifestError(f"{path}: duplicate manifest for {key}")
        out[key] = manifest
    return out

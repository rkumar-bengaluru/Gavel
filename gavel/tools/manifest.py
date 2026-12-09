"""Tool manifest: the governance facts about a tool (extended in M3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class ToolManifest:
    tool: str
    server: str
    risk: Literal["read", "write", "destructive"]
    model_visible: bool
    category: str

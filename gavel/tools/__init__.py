"""Tools shipped with Gavel."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from gavel.tools import toy
from gavel.tools.manifest import load_manifests
from gavel.tools.pins import has_pins, load_pins
from gavel.tools.registry import ToolDefinition, ToolRegistry

if TYPE_CHECKING:
    from gavel.tools.policy import PolicyBundle
    from gavel.tools.servers import ServerSpec

TOOLS = {"word_count": (toy.WORD_COUNT, toy.word_count)}

MANIFEST_ROOT = Path(__file__).parent / "manifests"


def local_registry(servers: Sequence[ServerSpec] = (), *, policy: PolicyBundle | None = None) -> ToolRegistry:
    """A fresh registry over the shipped manifests, with the pins of the toy server and of every configured
    server read from their pin files (gavel/pins/<server>.<impl>.json). A policy bundle (replay only) replaces
    manifests with its overlays and the lists with its own. The toy definitions are set here; an
    MCP server's arrive when the Pipeline opens it. Any read-only spec marks the registry read-only (M4a C1)."""
    pins = load_pins("toy", "local")
    for spec in servers:
        pins |= load_pins(spec.name, spec.impl)
    manifests = load_manifests(MANIFEST_ROOT)
    if policy is not None:
        manifests = {**manifests, **policy.manifests}
    registry = ToolRegistry(manifests, pins, policy.lists if policy is not None else None)
    registry.missing_pin_files = {s.name for s in servers if not has_pins(s.name, s.impl)}  # logged in tools.listed
    if any(s.read_only for s in servers):
        registry.mark_read_only_host()  # M4a C1: before any definition arrives
    registry.set_definitions("toy", [ToolDefinition.from_spec("toy", spec) for spec, _ in TOOLS.values()], impl="local")
    return registry

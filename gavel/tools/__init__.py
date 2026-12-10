"""Tools shipped with Gavel."""

from pathlib import Path

from gavel.tools import toy
from gavel.tools.manifest import load_manifests
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions

TOOLS = {"word_count": (toy.WORD_COUNT, toy.word_count)}

MANIFEST_ROOT = Path(__file__).parent / "manifests"


def local_registry() -> ToolRegistry:
    """A fresh registry over the shipped manifests, with the local tools' definitions pinned."""
    defs = [ToolDefinition.from_spec("toy", spec) for spec, _ in TOOLS.values()]
    registry = ToolRegistry(load_manifests(MANIFEST_ROOT), pins_from_definitions(defs))
    registry.set_definitions("toy", defs, impl="local")
    return registry

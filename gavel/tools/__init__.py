"""Tools shipped with Gavel."""

from gavel.tools import toy
from gavel.tools.manifest import ToolManifest

TOOLS = {"word_count": (toy.WORD_COUNT, toy.word_count)}

# One shared dict: ManifestGate and the Pipeline must see the same manifests object (R28).
MANIFESTS: dict[str, ToolManifest] = {
    "word_count": ToolManifest(tool="word_count", server="toy", risk="read", model_visible=True, category="text"),
}

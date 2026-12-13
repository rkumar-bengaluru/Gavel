"""An injectable policy bundle (plan C2): replacement named lists plus manifest overlays, for replay."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gavel.policies import PolicyError, PolicyLists, shipped_lists
from gavel.policies.rules import PolicyRules, shipped_rules
from gavel.tools.manifest import ManifestError, ToolKey, ToolManifest, load_manifests
from gavel.tools.registry import validate_policy_refs

LISTS_FILE = "lists.yaml"
RULES_FILE = "rules.yaml"
MANIFESTS_DIR = "manifests"


@dataclass(frozen=True)
class PolicyBundle:
    lists: PolicyLists
    manifests: Mapping[ToolKey, ToolManifest]  # overlays only: each replaces the shipped manifest with its key
    rules: PolicyRules | None = None  # None: the shipped rules


def _refuse_strays(root: Path) -> None:
    entries = sorted(root.iterdir())
    for e in entries:
        if not (e.name in (LISTS_FILE, RULES_FILE) and e.is_file()) and not (e.name == MANIFESTS_DIR and e.is_dir()):
            raise PolicyError(f"{e}: not part of a policy dir (only {LISTS_FILE}, {RULES_FILE} and {MANIFESTS_DIR}/)")
    mroot = root / MANIFESTS_DIR
    if not mroot.is_dir():
        return
    for d in sorted(mroot.iterdir()):
        if not d.is_dir():
            raise PolicyError(f"{d}: manifests/ holds only <server-dir>/<tool>.yaml")
        if not any(d.iterdir()):
            raise PolicyError(f"{d}: empty manifests/<dir>/ (an overlay dir holds <tool>.yaml files)")
        for f in sorted(d.iterdir()):
            if not (f.is_file() and f.suffix == ".yaml"):
                raise PolicyError(f"{f}: manifests/<dir>/ holds only <tool>.yaml files")


def _overlay_path(root: Path, key: ToolKey) -> Path:
    """The overlay file for a key: its directory is not the server name (windows_admin_mcp), so search by stem."""
    return next((root / MANIFESTS_DIR).glob(f"*/{key[1]}.yaml"))


def load_policy_bundle(path: Path) -> PolicyBundle:
    """Load and validate a policy dir. Every failure is a PolicyError naming the offending path."""
    from gavel.tools import MANIFEST_ROOT, local_registry  # lazily: gavel.tools' __init__ imports this module

    root = Path(path)
    if not root.is_dir():
        raise PolicyError(f"{root}: policy dir not found")
    lists_path = root / LISTS_FILE
    rules_path = root / RULES_FILE
    if not lists_path.exists() and not rules_path.exists() and not (root / MANIFESTS_DIR).exists():
        raise PolicyError(f"{root}: policy dir has no lists.yaml and no manifests/ and no rules.yaml")
    _refuse_strays(root)
    lists = PolicyLists.load(lists_path) if lists_path.exists() else shipped_lists()
    if rules_path.exists():
        rules = PolicyRules.load(rules_path, lists)
    else:
        rules = shipped_rules()
        rules.validate(lists, lists_path)  # replacement lists must still carry every list the shipped rules name
    try:
        overlays = load_manifests(root / MANIFESTS_DIR) if (root / MANIFESTS_DIR).is_dir() else {}
    except ManifestError as exc:
        raise PolicyError(str(exc)) from exc
    shipped = load_manifests(MANIFEST_ROOT)
    for key in sorted(overlays):
        if key not in shipped:
            raise PolicyError(f"{_overlay_path(root, key)}: overlay {key[0]}/{key[1]} is not in the shipped bundle")
    if not lists_path.exists() and not rules_path.exists() and not overlays:
        raise PolicyError(f"{root}: policy dir has no lists.yaml and no overlay manifests and no rules.yaml")
    bundle = PolicyBundle(lists, overlays, rules if rules_path.exists() else None)
    validate_policy_refs(
        local_registry(policy=bundle),
        sources={k: _overlay_path(root, k) for k in overlays},
        default_source=lists_path if lists_path.exists() else root,
    )
    return bundle

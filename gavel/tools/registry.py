"""ToolRegistry: manifests and live definitions keyed by (server, name), plus the bundle hash (design 5, 10.3)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from gavel.core.canon import sha256_hex
from gavel.models.base import ToolSpec
from gavel.policies import PolicyError, PolicyLists, list_name, shipped_lists
from gavel.policies.rules import PolicyRules, shipped_rules
from gavel.tools.host_mode import READ_ONLY_IMPLS, host_allows
from gavel.tools.manifest import EXECUTOR, ManifestError, Overlay, ToolKey, ToolManifest, check_aliases
from gavel.tools.proof import AWAITING_VM_PROOF
from gavel.tools.servers import ARG_GUARDED_IMPLS


class DuplicateVisibleTool(Exception):
    def __init__(self, names: Iterable[str]) -> None:
        self.names = sorted(names)
        super().__init__(f"model-visible tool names are not unique: {', '.join(self.names)}")


@dataclass(frozen=True)
class ToolDefinition:
    server: str
    name: str
    description: str
    input_schema: dict
    annotations: dict | None = None

    def pin_payload(self) -> dict:
        """The pinned definition: {name, description, inputSchema, annotations}, absent annotations null (design 10.3)."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations,
        }

    def pin_hash(self) -> str:
        """sha256(JCS(pin_payload()))."""
        return sha256_hex(self.pin_payload())

    @classmethod
    def from_spec(cls, server: str, spec: ToolSpec) -> ToolDefinition:
        return cls(server, spec.name, spec.description, spec.input_schema, None)


def pins_from_definitions(defs: Iterable[ToolDefinition]) -> dict[ToolKey, str]:
    """The pins these definitions would have: `gavel tools pin` writes them to a pin file, and tests use them.
    A running registry's pins come only from the pin files (gavel/tools/pins.py)."""
    return {(d.server, d.name): d.pin_hash() for d in defs}


def validate_policy_refs(
    registry: ToolRegistry, *, sources: Mapping[ToolKey, Path] | None = None, default_source: Path | None = None
) -> None:
    """Every `deny`, `allow` and `deny_resolved_names` list ref (`@lists/<name>`) must name an existing list
    (PolicyError, at Pipeline construction).
    A bundle load passes the overlay files (`sources`) and lists.yaml (`default_source`) so a failure names the file."""
    lists = registry.lists.lists
    for key, m in registry.manifests.items():
        refs = [(f"arg '{arg}': {field} {ref!r}", ref) for arg, pol in m.args_policy.items()
                for field, ref in (("deny", pol.deny), ("allow", pol.allow)) if ref is not None]
        if m.args_rules is not None and m.args_rules.deny_resolved_names is not None:
            refs.append((f"deny_resolved_names {m.args_rules.deny_resolved_names!r}", m.args_rules.deny_resolved_names))
        for what, ref in refs:
            name = list_name(ref)
            if name is None or name not in lists:
                src = (sources or {}).get(key, default_source)
                raise PolicyError(f"{src}: " * (src is not None) + f"{key[0]}/{key[1]} {what} names no known list")
    validate_closures(registry)


def validate_closures(registry: ToolRegistry) -> None:
    """Every `exposure_closure` member must be a manifest of the declaring tool's server that is model-visible with
    risk read, and a read declares none (ManifestError, at Pipeline construction). Closure goes through
    model-visible reads only: a probe or hidden tool is never exposed this way (D6, owner decision 15.11)."""
    for (server, tool), m in registry.manifests.items():
        if m.exposure_closure and m.risk == "read":
            raise ManifestError(f"{server}/{tool}: a read tool declares no exposure_closure")
        for name in m.exposure_closure:
            member = registry.manifests.get((server, name))
            if member is None:
                raise ManifestError(f"{server}/{tool}: exposure_closure names unknown tool {name!r}")
            if not member.model_visible or member.risk != "read":
                raise ManifestError(f"{server}/{tool}: exposure_closure member {name!r} must be a model-visible read")


class ToolRegistry:
    def __init__(
        self,
        manifests: dict[ToolKey, ToolManifest],
        pins: Mapping[ToolKey, str],
        lists: PolicyLists | None = None,
        rules: PolicyRules | None = None,
        *,
        allow_unproven: bool = False,  # D14: only tests/fakes.unproven_registry passes it (a static test holds this)
    ) -> None:
        for key, m in manifests.items():
            if key != (m.server, m.tool):
                raise ValueError(f"manifest key {key} does not match its manifest ({m.server}, {m.tool})")
        check_aliases(manifests)  # D14: a policy bundle's manifests are checked too
        self.overlay_profile: str | None = None  # set by local_registry(profile_name=): whose overlays the model sees
        self.manifests = manifests  # by reference: the gates and the pipeline see the same object
        self.pins = pins
        self.lists = lists if lists is not None else shipped_lists()  # no file is read at import time
        self.rules = rules if rules is not None else shipped_rules()  # never None (P7)
        self.definitions: dict[ToolKey, ToolDefinition] = {}
        self.impls: dict[str, str] = {}
        self.missing_pin_files: set[str] = set()  # configured servers with no pin file: all their tools unpinned
        self._read_only_host = False
        self._allow_unproven = allow_unproven
        self._enforced: frozenset[str] = frozenset()  # unbound: every declared C11 field is unenforced (D26)

    @property
    def enforced(self) -> frozenset[str]:
        """The interceptor ids that enforce declared manifest fields in this run (D26; empty until bound)."""
        return self._enforced

    def bind_enforcers(self, ids: Iterable[str]) -> None:
        """Set the enforcing interceptor ids (the Pipeline, at construction, before anything calls visible()).
        EXECUTOR is always bound: every Pipeline has a change executor, whose dispatch runs the precheck (D8) on
        every non-read call. Nothing else is: the rollback a harness-action inverse needs counts only while the
        rollback, settle_verify and snapshot wraps enforce. A rollback to a tool with an unenforced field is refused
        by the floor's available() check (C11, D26)."""
        self._enforced = frozenset(ids) | {EXECUTOR}

    def awaiting_proof(self, key: ToolKey) -> bool:
        """Hidden and refused until proven on a real machine (D14, gavel/tools/proof.py)."""
        return key in AWAITING_VM_PROOF and not self._allow_unproven

    def available(self, key: ToolKey) -> bool:
        """A manifest whose declared fields are all enforced in this chain, and not awaiting proof (C11, D14, D26)."""
        m = self.manifests.get(key)
        return m is not None and not m.unenforced(self._enforced) and not self.awaiting_proof(key)

    @property
    def arg_guarded(self) -> frozenset[str]:
        """Lock 5's servers (D24'): those whose recorded impl is in ARG_GUARDED_IMPLS (from self.impls)."""
        return frozenset(s for s, impl in self.impls.items() if impl in ARG_GUARDED_IMPLS)

    @property
    def read_only_host(self) -> bool:
        """Read-only host mode (M4a C1): set once by mark_read_only_host, never cleared."""
        return self._read_only_host

    def mark_read_only_host(self) -> None:
        """One-way: from here on visible() offers only what host_mode.host_allows admits (Lock 1)."""
        self._read_only_host = True

    def set_definitions(self, server: str, defs: list[ToolDefinition], *, impl: str) -> None:
        """Replace that server's definitions (a re-list). A read-only impl marks the registry read-only (C1), so a
        replay that loads the recorded definitions applies the same locks."""
        if impl in READ_ONLY_IMPLS:
            self.mark_read_only_host()
        defined = {d.name for d in defs} | {k[1] for k in self.definitions if k[0] != server}
        for key, m in sorted(self.manifests.items()):  # F28: an alias is never the name of anything a server defines
            for profile, o in sorted(m.description_overlays.items()):
                if o.alias in defined:
                    raise ManifestError(f"{key[0]}/{key[1]}: alias {o.alias!r} (profile {profile!r}) is a tool name "
                                        f"{server} or another server defines")
        self.definitions = {k: d for k, d in self.definitions.items() if k[0] != server}
        self.definitions.update({(server, d.name): d for d in defs})
        self.impls[server] = impl

    def pin_status(self, key: ToolKey) -> Literal["ok", "changed", "unpinned"]:
        pin, d = self.pins.get(key), self.definitions.get(key)
        if pin is None or d is None:
            return "unpinned"
        return "ok" if d.pin_hash() == pin else "changed"

    def manifest(self, key: ToolKey) -> ToolManifest | None:
        """Any manifest, hidden ones included."""
        return self.manifests.get(key)

    def harness_reads(self, at: str) -> list[ToolKey]:
        """The tools the harness reads on its own behalf at `at` (manifest harness_read.at), sorted."""
        return sorted(k for k, m in self.manifests.items() if m.harness_read is not None and m.harness_read.at == at)

    def _by_name(self) -> dict[str, list[ToolKey]]:
        """Model-visible tools that have a manifest and a definition, grouped by the name the model uses. A
        manifest that declares a field no interceptor in this chain enforces (C11, D26), or a tool awaiting VM
        proof (D14), is hidden as model_visible: false is, so it is neither offered nor resolved, and the gates
        refuse a call to it."""
        names: dict[str, list[ToolKey]] = defaultdict(list)
        for key in sorted(self.manifests):
            if self.manifests[key].model_visible and self.available(key) and key in self.definitions:
                names[key[1]].append(key)
        return names

    def clashes(self) -> list[str]:
        """Names offered by more than one server. Any model-visible tool with a definition counts, whatever
        its pin status: a changed or unpinned tool still clashes."""
        return sorted(n for n, keys in self._by_name().items() if len(keys) > 1)

    def check_unique(self) -> None:
        if clashing := self.clashes():
            raise DuplicateVisibleTool(clashing)

    def resolve(self, name: str) -> tuple[ToolKey, ToolManifest] | None:
        """A model-visible, non-clashing tool with a manifest and a definition, whatever its pin status:
        a changed definition must reach ToolPin, which denies it (rulings C9)."""
        keys = self._by_name().get(name, [])
        return (keys[0], self.manifests[keys[0]]) if len(keys) == 1 else None

    def visible(self) -> dict[str, ToolKey]:
        """What the model is offered: resolvable and pin_status ok and, in read-only host mode, admitted by
        host_allows (Lock 1)."""
        out = {}
        for name in self._by_name():
            if (r := self.resolve(name)) is not None and self.pin_status(r[0]) == "ok":
                out[name] = r[0]
        return self._host_filter(out)

    def _host_filter(self, visible: dict[str, ToolKey]) -> dict[str, ToolKey]:
        if not self.read_only_host:
            return visible
        return {name: key for name, key in visible.items() if host_allows(key, self.manifests.get(key))}

    def overlay(self, key: ToolKey) -> Overlay | None:
        """The overlay the model's profile sees for this tool (D14), if the manifest declares one."""
        m = self.manifests.get(key)
        return m.description_overlays.get(self.overlay_profile) if m is not None and self.overlay_profile else None

    @property
    def overlay_declared(self) -> bool:
        """True when some manifest declares an overlay for the run's profile: only then is it recorded (P2, F3b)."""
        return self.overlay_profile is not None and any(
            self.overlay_profile in m.description_overlays for m in self.manifests.values())

    def shown_description(self, key: ToolKey) -> str:
        """What the model reads about this tool: the overlay's description, else the pinned definition's."""
        o = self.overlay(key)
        return o.description if o is not None else self.definitions[key].description

    def aliases(self) -> dict[str, str]:
        """Alias -> canonical name for the visible tools with one (D14). resolve() never accepts an alias."""
        return {o.alias: name for name, key in self.visible().items() if (o := self.overlay(key)) and o.alias}

    def specs(self) -> list[ToolSpec]:
        """The visible tools as the model sees them: the overlay's alias and description where there is one."""
        out = []
        for name, key in self.visible().items():
            schema = {k: v for k, v in self.definitions[key].input_schema.items() if k != "$schema"}
            o = self.overlay(key)
            out.append(ToolSpec(name=o.alias if o and o.alias else name, description=self.shown_description(key),
                                input_schema=schema))
        return sorted(out, key=lambda s: s.name)

    def bundle_hash(self) -> str:
        return sha256_hex([self.manifests[k].model_dump(mode="json") for k in sorted(self.manifests)])

    def pins_hash(self) -> str:
        return sha256_hex(sorted([s, t, h] for (s, t), h in self.pins.items()))

    # --- startup events (written by the Pipeline) ------------------------------------

    def loaded_payload(self) -> dict:
        return {"bundle_hash": self.bundle_hash(), "tools": [list(k) for k in sorted(self.manifests)]}

    def listed(self) -> list[tuple[dict, list[dict]]]:
        """One (tools.listed payload, full definitions) per server with definitions."""
        return [self.listed_server(server) for server in sorted({k[0] for k in self.definitions})]

    def _listed_tool(self, server: str, d: ToolDefinition) -> dict:
        row = {"name": d.name, "hash": d.pin_hash(), "pin_status": self.pin_status((server, d.name))}
        m = self.manifests.get((server, d.name))
        if m is not None and (unenforced := m.unenforced(self._enforced)):
            row["unenforced"] = unenforced  # why the tool is hidden (C11, D26)
        if self.awaiting_proof((server, d.name)):
            row["awaiting_proof"] = "vm"  # why the tool is hidden (D14)
        return row

    def listed_server(self, server: str) -> tuple[dict, list[dict]]:
        """That server's tools.listed payload and full definitions (none after a failed re-list)."""
        defs = sorted((d for k, d in self.definitions.items() if k[0] == server), key=lambda d: d.name)
        payload = {
            "server": server,
            "impl": self.impls.get(server, "local"),
            "tools": [self._listed_tool(server, d) for d in defs],
            "clashes": sorted(set(self.clashes()) & {d.name for d in defs}),
        }
        if server in self.missing_pin_files:
            payload["pins"] = "missing"  # why every tool of this server is hidden
        if self.read_only_host:
            payload["host_mode"] = "read_only"  # why the mutating tools are hidden (M4a C1)
        return payload, [asdict(d) for d in defs]

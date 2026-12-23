"""What a run reports and offers (design 6.9, C9), a mixin of Pipeline moved verbatim out of pipeline.py
(M4b-1 D1), with `fingerprint` and `_with_artifacts` moved in from model_path.py (M6 D2), and the catalogue the core
tools read (M6 D5, D6). Like the other mixins it holds no dispatcher and no ticket key."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from gavel.core.exposure import CatalogueEntry
from gavel.intercept.contract import TransportResult
from gavel.intercept.wraps import POLICY_NEUTRAL
from gavel.tools.artifacts import artifact_tools
from gavel.tools.canary import CANARY_TOOLS, canary_handlers
from gavel.tools.core_tools import CORE_SPECS, core_handlers, summary_of
from gavel.tools.display import views_for
from gavel.tools.host_mode import ARTIFACT_SERVER, ARTIFACT_TOOLS

if TYPE_CHECKING:
    from gavel.core.views import ResultView
    from gavel.intercept.contract import Interceptor
    from gavel.models.base import ToolSpec
    from gavel.tools.manifest import ToolKey
    from gavel.tools.registry import ToolRegistry

CORE_TOOLS = frozenset(s.name for s in CORE_SPECS)


class RunReportMixin:
    # Provided by Pipeline.
    interceptors: tuple[Interceptor, ...]
    registry: ToolRegistry
    executor: Any
    log: Any
    servers: tuple[Any, ...]
    artifacts: bool
    core_tools: bool
    approval_port: Any
    qualify: bool = False  # set by _with_artifacts: the registry defines the canaries (M6 D16)

    def final_report(self) -> dict:
        """The ledger's verified / unverified / unknown lists for run.finished (6.9, B9); {} with no entry.
        Never raises: an unreadable ledger is reported as such, never as an empty one."""
        try:
            ledger = self.executor.ledger
            return {"ledger": ledger.report()} if len(ledger) else {}
        except Exception as exc:  # noqa: BLE001 - the run is being sealed: say what failed, fail closed
            return {"ledger": {"error": f"{type(exc).__name__}: {exc}"}}

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        """What the model is offered now: visible tools with an ok pin, re-read on every render."""
        return tuple(self.registry.specs())

    @property
    def views(self) -> dict[str, ResultView]:
        """How each tool's results are shown to the model (C9): from the run's manifests, so fixed for the run."""
        return views_for(self.registry)

    @property
    def catalogue(self) -> tuple[CatalogueEntry, ...]:
        """The visible tools, by the name the model sees, re-read on every call (D6). The core tools search only
        this, so they never name a hidden, unpinned, unavailable, unenforced or awaiting-proof tool (D26)."""
        visible, out = self.registry.visible(), []
        shown = {name: a for a, name in self.registry.aliases().items()}  # canonical -> alias (D14)
        for name, key in visible.items():
            m, text = self.registry.manifests[key], self.registry.shown_description(key)
            closure = tuple(shown.get(c, c) for c in m.exposure_closure if visible.get(c) == (key[0], c))  # visible now
            out.append(CatalogueEntry(shown.get(name, name), m.category, m.risk, closure, summary_of(text), text))
        return tuple(sorted(out, key=lambda e: e.name))

    @property
    def aliases(self) -> Mapping[str, str]:
        """Alias -> canonical tool name (D14): the loop maps a called alias before any gate runs."""
        return self.registry.aliases()

    @property
    def core_offered(self) -> list[tuple[str, ToolKey]]:
        """The core tools this run serves, by name. Lock 4 checks them beside the visible tools: a small profile
        needs them, and Lock 1 would hide them in read-only host mode without a word, so the run halts naming
        them instead (P8; whether they join host_allows is the owner's call in M6b)."""
        return [(n, (ARTIFACT_SERVER, n)) for n in sorted(CORE_TOOLS)] if self.core_tools else []

    def fingerprint(self) -> dict:
        """config.port for run.started (design 3.5): the active interceptors (policy-neutral wraps are left
        out so a replay's fingerprint equals the live one), the manifest bundle and pin hashes, and the
        servers' portable launch facts (ServerSpec.fingerprint: no machine paths)."""
        rows = [
            {"id": i.id, "version": i.version, "mode": i.mode, "kind": str(i.kind), "priority": i.priority}
            for i in self.interceptors
            if i.id not in POLICY_NEUTRAL
        ]
        ext = [f"{d.id}@{d.version}" for i in self.interceptors for d in getattr(i, "external", ())]  # policy_gate's
        return {
            "interceptors": sorted(rows, key=lambda r: (r["id"], r["version"])),
            "manifest_bundle_hash": self.registry.bundle_hash(),
            "pins_hash": self.registry.pins_hash(),
            "policy_lists_hash": self.registry.lists.hash(),
            "policy_rules_hash": self.registry.rules.hash(),  # M4b-1 (D4); a recording without it is refused (D5)
            "servers": [s.fingerprint() for s in self.servers],
            "executor": self.executor.fingerprint(),
            "artifacts": self.artifacts,  # C10: replay builds the Pipeline and registry with the same value
            "approval_port": self.approval_port is not None,  # M4a T12: replay builds no port when false
            **({"core_tools": True} if self.core_tools else {}),  # M6 D5: only when on, so frontier runs keep theirs
            **({"overlay_profile": self.registry.overlay_profile} if self.registry.overlay_declared else {}),  # D14
            **({"qualify": True} if self.qualify else {}),  # M6 D16, F3c: only when on, so other runs keep theirs
            **({"policy_deciders": ext} if ext else {}),  # M3 C: only with external deciders, likewise
        }

    def _with_artifacts(self, tools: Mapping[str, Callable[[dict], Any]] | None, on: bool, transport: Any) -> dict:
        """The local tools: `tools`, plus every local tool of server `gavel` the registry defines: the two artifact
        tools when `on` (`gavel run`; C10), the four core tools when the registry defines them (a small profile;
        M6 D5) and the three canaries when it defines them (a qualify run; M6 D16, which also sets `qualify`). They
        read this Pipeline's log or catalogue when called, or answer fixed text, and run on its local route, so the
        Dispatcher logs them (replay serves them). ValueError when `on` but the registry has no local server `gavel`,
        when it defines a `gavel` tool not served, or only some core tools or canaries (`local_registry(...,
        artifacts=, core=, qualify=)` sets them the same), or when a custom transport would replace the local route."""
        local = self.registry.impls.get(ARTIFACT_SERVER) == "local"
        defined = {n for s, n in self.registry.definitions if s == ARTIFACT_SERVER} if local else set()
        core, canary = bool(defined & CORE_TOOLS), bool(defined & CANARY_TOOLS)
        served = (ARTIFACT_TOOLS if on else frozenset()) | (CORE_TOOLS if core else frozenset()) \
            | (CANARY_TOOLS if canary else frozenset())
        if (on and not local) or defined - served or (core and CORE_TOOLS - defined) \
                or (canary and CANARY_TOOLS - defined):
            raise ValueError(f"artifacts={on} but the registry defines gavel tools {sorted(defined)}, not the artifact "
                             f"tools, core tools and canaries served {sorted(served)}: build it with "
                             "local_registry(..., artifacts=, core=, qualify=) set the same")
        if served and transport is not None:
            raise ValueError("the gavel tools need the local route: pass tools=, not transport=")
        self.artifacts, self.core_tools, self.qualify = on, core, canary
        out = dict(tools or {})
        if on:
            out |= artifact_tools(lambda: self.log.events, self.views)
        if core:  # a core handler returns its text: sent as written, never JSON-encoded again
            out |= {n: (lambda args, f=f: TransportResult(f(args), False, {}))
                    for n, f in core_handlers(lambda: self.catalogue).items()}
        if canary:  # fixed text from a local handler: a canary never reaches a server (D16)
            out |= {n: (lambda args, f=f: TransportResult(f(args), False, {})) for n, f in canary_handlers().items()}
        return out

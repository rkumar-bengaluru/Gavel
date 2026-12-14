"""What a run reports and offers (design 6.9, C9), a mixin of Pipeline moved verbatim out of pipeline.py
(M4b-1 D1), with `fingerprint` and `_with_artifacts` moved in from model_path.py (M6 D2). Like the other mixins
it holds no dispatcher and no ticket key."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from gavel.intercept.wraps import POLICY_NEUTRAL
from gavel.tools.artifacts import artifact_tools
from gavel.tools.display import views_for
from gavel.tools.host_mode import ARTIFACT_SERVER

if TYPE_CHECKING:
    from gavel.core.views import ResultView
    from gavel.intercept.contract import Interceptor
    from gavel.models.base import ToolSpec
    from gavel.tools.registry import ToolRegistry


class RunReportMixin:
    # Provided by Pipeline.
    interceptors: tuple[Interceptor, ...]
    registry: ToolRegistry
    executor: Any
    log: Any
    servers: tuple[Any, ...]
    artifacts: bool
    approval_port: Any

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

    def fingerprint(self) -> dict:
        """config.port for run.started (design 3.5): the active interceptors (policy-neutral wraps are left
        out so a replay's fingerprint equals the live one), the manifest bundle and pin hashes, and the
        servers' portable launch facts (ServerSpec.fingerprint: no machine paths)."""
        rows = [
            {"id": i.id, "version": i.version, "mode": i.mode, "kind": str(i.kind), "priority": i.priority}
            for i in self.interceptors
            if i.id not in POLICY_NEUTRAL
        ]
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
        }

    def _with_artifacts(self, tools: Mapping[str, Callable[[dict], Any]] | None, on: bool, transport: Any) -> dict:
        """The local tools: `tools`, plus the two artifact tools when `on` (`gavel run`; C10). They read this
        Pipeline's log when called and run on its local route, so the Dispatcher logs them (replay serves them).
        ValueError when `on` disagrees with the registry (`local_registry(..., artifacts=)` defines server `gavel`
        as impl local), or when a custom transport would replace the local route that runs them."""
        if on != (self.registry.impls.get(ARTIFACT_SERVER) == "local"):
            raise ValueError(f"artifacts={on} but the registry {'lacks' if on else 'defines'} the artifact tools: "
                             "build it with local_registry(..., artifacts=) set the same")
        if on and transport is not None:
            raise ValueError("artifacts=True needs the local route: pass tools=, not transport=")
        self.artifacts = on
        if not on:
            return dict(tools or {})
        return {**(tools or {}), **artifact_tools(lambda: self.log.events, self.views)}

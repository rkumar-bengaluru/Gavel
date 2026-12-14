"""What a run reports and offers (design 6.9, C9), a mixin of Pipeline moved verbatim out of pipeline.py
(M4b-1 D1). Like the other mixins it holds no dispatcher and no ticket key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gavel.tools.display import views_for

if TYPE_CHECKING:
    from gavel.core.views import ResultView
    from gavel.models.base import ToolSpec
    from gavel.tools.registry import ToolRegistry


class RunReportMixin:
    # Provided by Pipeline.
    registry: ToolRegistry
    executor: Any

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

"""Result views from the manifests' `display` field (render policy v3, M4a C9; enum tables C14)."""

from __future__ import annotations

from collections.abc import Mapping

from gavel.core.views import ResultView
from gavel.tools.registry import ToolRegistry
from gavel.verify.normalise import START_TYPE_NAMES, STATUS_NAMES, TASK_STATE_NAMES

ENUM_TABLES: dict[str, Mapping[int, str]] = {
    "service_status": {i: n for i, n in enumerate(STATUS_NAMES, start=1)},  # ServiceControllerStatus 1..7
    "service_start_mode": dict(enumerate(START_TYPE_NAMES)),  # ServiceStartMode 0..4
    "task_state": dict(enumerate(TASK_STATE_NAMES)),  # ScheduledTask StateEnum 0..4
    # System.Diagnostics.ProcessPriorityClass: a flag-like value set, not 0..n (M4b-1 T6; .NET read in tests/windows_host)
    "process_priority": {16384: "BelowNormal", 32768: "AboveNormal", 32: "Normal", 64: "Idle", 128: "High", 256: "RealTime"},
}


def views_for(registry: ToolRegistry) -> dict[str, ResultView]:
    """Tool name (as the model calls it) -> its view, for every manifest with `display`, hidden ones included: the
    views depend only on the run's manifests, so render stays a pure function of the log. A name whose servers
    declare different views gets none (a clashing name is never resolved, so its results are the harness's)."""
    out: dict[str, ResultView] = {}
    clashing: set[str] = set()
    for key in sorted(registry.manifests):
        m = registry.manifests[key]
        if m.display is None:
            continue
        view = ResultView({k: ENUM_TABLES[t] for k, t in m.display.enums.items()}, m.display.as_list)
        if out.setdefault(m.tool, view) != view:
            clashing.add(m.tool)
    return {name: v for name, v in out.items() if name not in clashing}

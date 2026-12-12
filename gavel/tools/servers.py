"""MCP server specs: how to launch a server, and the portable facts the fingerprint records (design 3.5).

Pure data: nothing here imports the MCP SDK. gavel/mcp/dispatch.py turns a ServerSpec into a session.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from gavel.bench.winsim.faults import FAULTS as WINSIM_FAULTS  # no MCP SDK behind it

WINSIM_SCENARIO = Path(__file__).resolve().parents[1] / "bench" / "winsim" / "scenarios" / "basic.yaml"  # packaged


@dataclass(frozen=True)
class ServerSpec:
    name: str  # the logical server, e.g. windows-admin-mcp
    impl: str  # the implementation behind it, e.g. winsim
    executable: str  # the interpreter: machine-specific, never in the fingerprint
    argv: tuple[str, ...]
    package: str
    commit: str | None
    launch: tuple[tuple[str, object], ...]  # the portable launch facts
    env: tuple[tuple[str, str], ...] = (("PYTHONUTF8", "1"),)  # stdio_client does not inherit the parent's env
    call_timeout_s: float = 60.0
    inproc: object | None = field(default=None, compare=False, kw_only=True)  # test-only: an in-process mcp Server

    def fingerprint(self) -> dict:
        """What run.started records about this server: no executable, argv or other absolute path."""
        return {
            "name": self.name,
            "impl": self.impl,
            "package": self.package,
            "commit": self.commit,
            "launch": dict(self.launch),
        }


def winsim_spec(
    scenario: Path,
    seed: int,
    time_scale: float = 1.0,
    require_confirmation: bool = True,
    *,
    fault: str = "clean",
    fault_slot: int = 1,
    call_timeout_s: float = 60.0,
) -> ServerSpec:
    """WinSim standing in for windows-admin-mcp, launched as `python -m gavel.bench.winsim`. The fault and its
    slot are launch facts (D10): the fingerprint records them, and the seed seeds the fault's parameters."""
    if fault not in WINSIM_FAULTS:
        raise ValueError(f"unknown WinSim fault {fault!r}; expected one of {list(WINSIM_FAULTS)}")
    if isinstance(fault_slot, bool) or not isinstance(fault_slot, int) or fault_slot < 1:
        raise ValueError(f"fault_slot must be an integer >= 1, got {fault_slot!r}")
    module = "gavel.bench.winsim"
    confirm = "true" if require_confirmation else "false"
    return ServerSpec(
        name="windows-admin-mcp",
        impl="winsim",
        executable=sys.executable,
        argv=(
            "-m", module, "--scenario", str(scenario), "--seed", str(seed), "--time-scale", str(time_scale),
            "--require-confirmation", confirm, "--fault", fault, "--fault-slot", str(fault_slot),
        ),
        package=module,
        commit=None,
        launch=(
            ("module", module),
            ("seed", seed),
            ("time_scale", time_scale),
            ("require_confirmation", require_confirmation),
            ("scenario_sha256", hashlib.sha256(Path(scenario).read_bytes()).hexdigest()),  # as WinSim hashes it
            ("fault", fault),
            ("fault_slot", fault_slot),
        ),
        call_timeout_s=call_timeout_s,
    )


IMPLS: dict[str, tuple[str, Callable[..., ServerSpec]]] = {"winsim": ("windows-admin-mcp", winsim_spec)}

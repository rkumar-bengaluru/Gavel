"""The environment controller (M4b-1 D20): revert a target machine to a checkpoint, start it, wait until it is
ready, collect its logs and read its state out of band, with no MCP and no dispatcher.

Backends: WinSimEnv (gavel/env/stub.py) over WinSim's state file; M4b-2 adds HyperVEnv. `check_ready` is a pure
data check of what a backend reports: it runs nothing. Importing this package pulls in no gavel.mcp, no MCP SDK and
no pipeline, batch or dispatcher module, and its own files import no gavel.intercept (import-linter contracts 1 and
2; tests/env/test_env_contract.py).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from gavel.tools.servers import ServerSpec
from gavel.tools.wam import WAM_PIN, WamPin

MIN_PWSH = (7, 5)  # the M4a runner limit (gavel/windows/ps.py): pwsh below 7.5 is refused
CODES = ("guest_not_elevated", "wam_pin_mismatch", "pwsh_too_old", "ssh_unreachable", "servers_open",
         "unknown_checkpoint", "unknown_probe", "not_found", "write_failed")


class EnvError(Exception):
    """An environment refusal: `code` is one of CODES."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in CODES:
            raise ValueError(f"unknown EnvError code {code!r}")
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EnvReady:
    """What a backend reports once its machine answers. M4b-2 adds the guest code fields (F16)."""

    os_build: str
    ps_version: str
    pwsh_version: str
    elevated: bool
    wam_dist_sha256: str
    ssh_ok: bool


class EnvController(Protocol):
    name: str

    async def revert(self, checkpoint: str) -> None: ...

    async def start(self) -> None: ...

    async def wait_ready(self, timeout_s: float) -> EnvReady: ...

    async def collect_logs(self, dest: Path) -> list[Path]: ...

    async def oob_probe(self, name: str, args: Mapping[str, str]) -> Any: ...

    def server_specs(self) -> list[ServerSpec]: ...


def _version(v: object) -> tuple[int, int] | None:
    m = re.match(r"(\d+)\.(\d+)(?:\D|$)", v) if isinstance(v, str) else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def check_ready(ready: EnvReady, pin: WamPin = WAM_PIN) -> EnvReady:
    """Refuse a machine Gavel must not run on (fail closed: only exactly True passes a flag, and a pwsh version
    that does not parse as MAJOR.MINOR is too old). Raises EnvError guest_not_elevated, wam_pin_mismatch,
    pwsh_too_old or ssh_unreachable, checked in that order; returns `ready` when it passes."""
    if ready.elevated is not True:
        raise EnvError("guest_not_elevated")
    if ready.wam_dist_sha256 != pin.dist_sha256:
        raise EnvError("wam_pin_mismatch", f"WAM dist {ready.wam_dist_sha256!r}, pinned {pin.dist_sha256}")
    version = _version(ready.pwsh_version)
    if version is None or version < MIN_PWSH:
        raise EnvError("pwsh_too_old", f"pwsh {ready.pwsh_version!r}, need {MIN_PWSH[0]}.{MIN_PWSH[1]} or later")
    if ready.ssh_ok is not True:
        raise EnvError("ssh_unreachable")
    return ready

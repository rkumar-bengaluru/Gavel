"""A WinSim that hangs (M4b-1 Task 10, D16): test fake, impl `test`, launched as a Python script server.

    python hang_winsim.py --marker PATH --hang after|before [--confirm-off PATH] -- <python -m gavel.bench.winsim args>

It is WinSim (`python -m gavel.bench.winsim`, so `--state-file` works as there) with three changes:

- when the marker file exists, the next `confirm_action` deletes it and hangs forever: `--hang after` runs the
  confirmed action first and saves the state file (the change is committed), `--hang before` runs nothing. The hang
  blocks the whole process (no request is answered any more), as an unresponsive WAM would;
- when the `--confirm-off` file exists at launch, it serves `requireConfirmation: false`;
- its config_get reports an absolute audit path, as real WAM's config must (M4a C13: the impl is not winsim).

Nothing here touches the machine: it is WinSim, over a scenario file.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from gavel.bench.winsim import __main__ as winsim_main
from gavel.bench.winsim import server as winsim_server

AUDIT_PATH = "C:\\wam-state\\windows-admin-mcp-audit.jsonl"


def _hang() -> None:
    while True:
        time.sleep(3600)


def main(argv: list[str]) -> None:
    split = argv.index("--")
    p = argparse.ArgumentParser(prog="hang_winsim.py")
    p.add_argument("--marker", type=Path, required=True)
    p.add_argument("--hang", choices=("after", "before"), required=True)
    p.add_argument("--confirm-off", type=Path, default=None)
    a = p.parse_args(argv[:split])
    rest = argv[split + 1:]
    state_file = Path(rest[rest.index("--state-file") + 1]) if "--state-file" in rest else None
    if a.confirm_off is not None and a.confirm_off.exists():
        rest = [*rest, "--require-confirmation", "false"]

    confirm = winsim_server._WinSim.confirm_action
    config = winsim_server._WinSim._config

    async def confirm_action(self: Any, args: dict[str, Any]) -> Any:
        if not a.marker.exists():
            return await confirm(self, args)
        a.marker.unlink()
        if a.hang == "after":
            await confirm(self, args)
            if state_file is not None:
                self.state.save_state(state_file)  # committed: the change outlives this process
        _hang()

    def absolute_audit(self: Any) -> dict[str, Any]:
        out = config(self)
        out["audit"]["path"] = AUDIT_PATH
        return out

    winsim_server._WinSim.confirm_action = confirm_action  # type: ignore[method-assign]
    winsim_server._WinSim._config = absolute_audit  # type: ignore[method-assign]
    winsim_main.main(rest)


if __name__ == "__main__":
    main(sys.argv[1:])

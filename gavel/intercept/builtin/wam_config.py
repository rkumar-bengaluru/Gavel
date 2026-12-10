"""WamConfigGate: refuse to start unless windows-admin-mcp asks for confirmation (design 5.7).

The Pipeline reads WAM's config_get at agent_startup, through the Dispatcher's harness-read path, and hands
the result in as ctx.attrs["harness_reads"]. The second 5.7 check (an absolute audit.path) is deferred to M4:
WinSim reports WAM's default relative path.
"""

from __future__ import annotations

import json

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Halt, Hook, InterceptContext, Kind, Mode, Verdict

READ_KEY = "windows-admin-mcp/config_get"


class WamConfigGate:
    id = "wam_config"
    version = "1"
    kind = Kind.GATE
    hooks = frozenset({Hook.AGENT_STARTUP})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, *, mode: Mode = "enforce") -> None:
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        read = (ctx.attrs.get("harness_reads") or {}).get(READ_KEY)
        if read is None:
            return None  # no windows-admin-mcp configured
        if not isinstance(read, dict) or read.get("is_error") is not False:
            refused = read.get("refused") if isinstance(read, dict) else None
            return Halt(f"wam_config_unreadable:{refused}" if refused else "wam_config_unreadable")
        try:
            config = json.loads(read.get("text"))
        except (TypeError, ValueError):
            return Halt("wam_config_unreadable")
        if not isinstance(config, dict):
            return Halt("wam_config_unreadable")
        safety = config.get("safety")
        if not isinstance(safety, dict) or safety.get("requireConfirmation") is not True:
            return Halt("wam_confirmation_off")
        return None

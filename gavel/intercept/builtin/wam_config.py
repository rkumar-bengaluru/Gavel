"""WamConfigGate: refuse to start unless windows-admin-mcp asks for confirmation (design 5.7).

The Pipeline reads WAM's config_get at agent_startup, through the Dispatcher's harness-read path, and hands
the result in as ctx.attrs["harness_reads"]. The second 5.7 check (an absolute audit.path, M4a C13) applies when a
configured windows-admin-mcp impl (ctx.attrs["servers"], {name: impl}) is not winsim: WinSim reports WAM's default
relative path. The gate keys on "WAM configured", not on the read being present.
"""

from __future__ import annotations

import json
import ntpath
import re

from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Halt, Hook, InterceptContext, Kind, Mode, Verdict

WAM_SERVER = "windows-admin-mcp"
READ_KEY = f"{WAM_SERVER}/config_get"


class WamConfigGate:
    id = "wam_config"
    version = "2"
    kind = Kind.GATE
    hooks = frozenset({Hook.AGENT_STARTUP})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, *, mode: Mode = "enforce") -> None:
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        read = (ctx.attrs.get("harness_reads") or {}).get(READ_KEY)
        impl = (ctx.attrs.get("servers") or {}).get(WAM_SERVER)
        if read is None:
            # Configured but never read (a manifest without harness_read): fail closed, not "no WAM".
            return Halt("wam_config_unreadable:no_harness_read") if impl is not None else None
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
        if impl is not None and impl != "winsim" and not _absolute(config.get("audit")):
            return Halt("wam_audit_path_relative")
        return None


def _absolute(audit: object) -> bool:
    """audit.path is a string with a drive or UNC root (ntpath.isabs alone accepts a rooted path with no drive)."""
    path = audit.get("path") if isinstance(audit, dict) else None
    if not isinstance(path, str):
        return False
    # splitroot, not isabs: the result is the same on every Python (isabs changed in 3.13) and a root with no tail is refused.
    drive, root, tail = ntpath.splitroot(path)
    return bool(root and tail and _FILE_ROOT.fullmatch(drive.replace("/", "\\")))


# X:  |  \\?\X:  |  \\host\share  |  \\?\UNC\host\share (host is never "?" or "."; every other \\?\ and all \\.\ refused)
_FILE_ROOT = re.compile(r"[A-Za-z]:|\\\\\?\\[A-Za-z]:|\\\\[^\\?.][^\\]*\\[^\\]+|\\\\\?\\UNC\\[^\\]+\\[^\\]+")

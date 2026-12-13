"""Read-only host mode (M4a C1-C3): what may reach real windows-admin-mcp and gavel-probes on this machine.

The mode follows from the backend, never a flag: a registry is read-only once any configured ServerSpec is
read-only (`ServerSpec.read_only`) or a read-only impl lists tools into it, and nothing clears it. Five locks
use the helpers here:
  1. the registry hides every tool `host_allows` rejects (`ToolRegistry.visible`);
  2. the floor refuses every such call, model or harness (`read_only_host`), then every call whose arguments
     `host_args_bad` rejects (`read_only_host_arg`; gavel/intercept/floor.py);
  3. the Dispatcher refuses the same for a read-only server, and its transport boundary sends nothing that is
     not `sendable` or has bad arguments (gavel/mcp/dispatch.py);
  4. startup refuses: `check_pipeline` at Pipeline construction, and agent_startup halts if anything visible
     fails `host_allows`;
  5. the argument-content refusal (`host_args_ok`): WAM interpolates arguments into PowerShell and only doubles
     the ASCII `'`, so a curly quote, `$`, backtick, control or non-ASCII character could leave its strings.

This module imports nothing from gavel.mcp and ToolRegistry only for type checking (registry.py imports it).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from gavel.tools.manifest import ToolKey, ToolManifest
from gavel.tools.servers import PROBES_SERVER_NAME, READ_ONLY_IMPLS
from gavel.windows import host as windows_host  # ctypes only, no PowerShell (C3)

if TYPE_CHECKING:
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

__all__ = [
    "ARTIFACT_TOOLS", "PROBES_SERVER_NAME", "READ_ONLY_IMPLS", "WAM_MUTATING", "WAM_READ_TOOLS", "WAM_SERVER",
    "ReadOnlyHostViolation", "check_pipeline", "host_allows", "host_args_bad", "host_args_ok",
    "read_only_violations", "sendable",
]

WAM_SERVER = "windows-admin-mcp"
# The 42 tools of the pinned fork (C2), taken from its source.
WAM_READ_TOOLS = frozenset({
    "diagnose_service", "system_health", "events_query", "events_logs_list", "events_sources_list", "events_explain",
    "events_summary", "network_ping", "network_check_port", "network_dns", "network_connections", "events_watch",
    "services_watch", "system_changes", "error_trends", "service_restarts", "processes_list", "processes_get",
    "processes_ports", "config_get", "pending_actions", "audit_query", "scheduler_list", "scheduler_get",
    "scheduler_history", "services_list", "services_get",
})
WAM_MUTATING = frozenset({
    "services_start", "services_stop", "services_restart", "services_set_startup", "services_bulk", "scheduler_bulk",
    "scheduler_enable", "scheduler_disable", "scheduler_run", "scheduler_create", "scheduler_delete", "processes_kill",
    "confirm_action", "cancel_action", "config_reload",
})
ARTIFACT_TOOLS = frozenset({"read_artifact", "grep_artifact"})  # server "gavel": local, never reach PowerShell
ARTIFACT_SERVER = "gavel"
_FORBIDDEN = frozenset("'\"`$")
_MAX_DEPTH = 64  # deeper arguments are refused outright (fail closed), never walked


class ReadOnlyHostViolation(Exception):
    """Read-only host mode refuses to build: an elevated token, or manifests that would let a write through."""


def _name_clause(server: str, name: str) -> bool:
    """The allowlist by name alone (C2): a WAM read tool, a gavel-probes probe, or a Gavel artifact tool."""
    if server == WAM_SERVER:
        return name in WAM_READ_TOOLS and name not in WAM_MUTATING
    if server == PROBES_SERVER_NAME:
        return name.startswith("probe_")
    return server == ARTIFACT_SERVER and name in ARTIFACT_TOOLS


def host_allows(key: ToolKey, manifest: ToolManifest | None) -> bool:
    """Lock 1-3's allowlist: the name clause and a safe manifest (risk read, no native gate, no inverse). A probe
    must also be a hidden harness read. False with no manifest."""
    if manifest is None or (manifest.server, manifest.tool) != tuple(key):
        return False
    if manifest.risk != "read" or manifest.native_gate != "none" or manifest.inverse is not None:
        return False
    server, name = key
    if server == PROBES_SERVER_NAME and not (manifest.harness_read is not None and manifest.model_visible is False):
        return False
    return _name_clause(server, name)


def sendable(server: str, name: str) -> bool:
    """The name-only part of the allowlist, for the transport boundary: no other server's tool is ever sent."""
    if server == WAM_SERVER:
        return name in WAM_READ_TOOLS
    if server == PROBES_SERVER_NAME:
        return name.startswith("probe_")
    return False


def _bad_string(s: str) -> bool:
    return not all(0x20 <= ord(c) <= 0x7E and c not in _FORBIDDEN for c in s)


def _walk(value: object, path: tuple[str, ...]) -> tuple[str, ...] | None:
    if len(path) > _MAX_DEPTH:
        return path
    if isinstance(value, str):
        return path if _bad_string(value) else None
    if value is None or isinstance(value, bool | int | float):
        return None
    if isinstance(value, list | tuple):
        for i, item in enumerate(value):
            if (bad := _walk(item, (*path, str(i)))) is not None:
                return bad
        return None
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            return (*path, "?")  # a key that is not a string: never sent (fail closed)
        for k in sorted(value):
            if _bad_string(k):
                return (*path, k)
            if (bad := _walk(value[k], (*path, k))) is not None:
                return bad
        return None
    return path  # any other type: refused (fail closed)


def host_args_bad(args: object) -> str | None:
    """Lock 5: the dotted path of the first offending string (dict keys included, sorted key order, any depth),
    else None. A string offends unless every character is printable ASCII (0x20-0x7E) and none is ' " ` or $.
    Offending arguments at the top level (not a dict) give "(args)"."""
    bad = _walk(args, ())
    if bad is None:
        return None
    return ".".join(bad) or "(args)"


def host_args_ok(args: object) -> bool:
    return host_args_bad(args) is None


def read_only_violations(registry: ToolRegistry) -> list[str]:
    """The tool names whose manifests would let a write through in read-only host mode, sorted: a WAM mutating
    tool relabelled risk: read, or a tool the name clause admits that has a native gate or an inverse."""
    relabelled = {n for (s, n), m in registry.manifests.items() if s == WAM_SERVER and n in WAM_MUTATING
                  and m.risk == "read"}
    unsafe = {n for (s, n), m in registry.manifests.items() if _name_clause(s, n)
              and (m.native_gate != "none" or m.inverse is not None)}
    return sorted(relabelled | unsafe)


def check_pipeline(registry: ToolRegistry, servers: Sequence[ServerSpec], run_mode: str) -> None:
    """Lock 4 at Pipeline construction (C1-C3): mark the registry read-only when any spec is; refuse an elevated
    token (not in replay, which reaches no machine) and any manifest read_only_violations names."""
    if any(s.read_only for s in servers):
        registry.mark_read_only_host()
        if run_mode != "replay" and windows_host.is_elevated():
            raise ReadOnlyHostViolation("elevated")
    if registry.read_only_host and (names := read_only_violations(registry)):
        raise ReadOnlyHostViolation(", ".join(names))

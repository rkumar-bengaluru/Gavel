"""Harness actions (M4b-1 D12): where a derived harness-action inverse is sent, and whether it can be sent at all.

A harness action runs on the Gavel-owned gavel-actions server (`action_<a>`), or, on WinSim and the test fake,
as `sim_action_<a>` on windows-admin-mcp. Real WAM never gets a `sim_action_*` fallback (F30): with neither, the
key is None, the snapshot is not reversible, and under D13 the call is refused. So is a restore whose command line
would not fit (F9): the parameters ride base64 JSON inside -EncodedCommand, measured with the runner's own encoding
(gavel.windows.ps.encoded_length, pure: it reads the script file and runs nothing). Nothing here sends or holds state.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING

from gavel.tools.host_mode import WAM_SERVER
from gavel.tools.manifest import Effect
from gavel.tools.servers import ACTIONS_SERVER_NAME
from gavel.windows.ps import ACTION_SCRIPTS_ROOT, MAX_COMMAND_LINE, encoded_length  # pure: no PowerShell runs

if TYPE_CHECKING:
    from gavel.change.types import InverseAction
    from gavel.tools.manifest import ToolKey, ToolManifest
    from gavel.tools.servers import ServerSpec

ACTIONS_SERVER = ACTIONS_SERVER_NAME
# action -> its fixed script id in gavel/windows/action_scripts (gavel/windows/actions.py serves the same set).
HARNESS_ACTIONS: Mapping[str, str] = MappingProxyType({"task_restore_xml": "task_restore_xml"})
ACTION_IMPLS = frozenset({"actions", "test"})  # M4b-2 adds vm_actions
SIM_ACTION_IMPLS = frozenset({"winsim", "test"})
# The shell's path and SHELL_ARGS share the command line with the -EncodedCommand argument: kept free (F9).
COMMAND_HEADROOM = 1024
NOT_REVERSIBLE = "Gavel could not prepare a restore for this target, so it will not run the change."  # D13


def harness_action_key(action: str, servers: Sequence[ServerSpec]) -> ToolKey | None:
    """(gavel-actions, action_<a>) when gavel-actions is configured with impl actions or test; else
    (windows-admin-mcp, sim_action_<a>) only when windows-admin-mcp is impl winsim or test; else None (F30).
    An action Gavel does not know is None too (fail closed)."""
    if action not in HARNESS_ACTIONS:
        return None
    impls = {s.name: s.impl for s in servers}
    if impls.get(ACTIONS_SERVER) in ACTION_IMPLS:
        return ACTIONS_SERVER, f"action_{action}"
    if impls.get(WAM_SERVER) in SIM_ACTION_IMPLS:
        return WAM_SERVER, f"sim_action_{action}"
    return None


def fits_command_line(action: str, args: Mapping[str, object]) -> bool:
    """Whether the action's runner command line, these args included, stays under the Windows limit (F9)."""
    script = HARNESS_ACTIONS.get(action)
    if script is None:
        return False
    return encoded_length(script, args, scripts_root=ACTION_SCRIPTS_ROOT) + COMMAND_HEADROOM < MAX_COMMAND_LINE


def reversible(m: ToolManifest, inverse: Sequence[InverseAction], servers: Sequence[ServerSpec]) -> bool:
    """Whether a snapshot with this derived inverse can be rolled back (design 6.3, D13): inverse_op with plain tool
    actions; snapshot_restore with harness actions that each have a key here and fit the command line."""
    if not inverse:
        return False
    if m.reversibility == "inverse_op":
        return all(a.harness_action is None for a in inverse)
    if m.reversibility == "snapshot_restore":
        return all(a.harness_action is not None and harness_action_key(a.harness_action, servers) is not None
                   and fits_command_line(a.harness_action, a.args) for a in inverse)
    return False


def restore_target(a: InverseAction) -> str:
    """The scope resource a harness action restores: `task:<path><name>` for task_restore_xml."""
    return f"task:{a.args.get('path')}{a.args.get('name')}"


def restore_effects(scope: Mapping[str, dict]) -> list[tuple[str, Effect]]:
    """What a restore must show for each snapshot resource: a task exists again with the snapshot's xml_core_hash
    (a changed Principal is the documented caveat, not a mismatch); a service has the snapshot's status."""
    out: list[tuple[str, Effect]] = []
    for res, row in scope.items():
        if res.startswith("task:"):
            out += [(res, Effect(resource=res, field="exists", equals=True)),
                    (res, Effect(resource=res, field="xml_core_hash", equals=row.get("xml_core_hash")))]
        else:
            out.append((res, Effect(resource=res, field="status", equals=row.get("status"))))
    return out

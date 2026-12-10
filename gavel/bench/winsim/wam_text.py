"""WAM's output text: JSON.stringify shapes, PowerShell 5.1 enum integers and error records.

Shapes follow the windows-admin-mcp fork at 35b2c93 (src/modules/services/index.ts, src/utils/powershell.ts).
"""

from __future__ import annotations

import json
import math
from typing import Any

# PowerShell 5.1 ConvertTo-Json writes these enums as integers. fidelity: unconfirmed (M4 traces)
STATUS_INT = {
    "Stopped": 1,
    "StartPending": 2,
    "StopPending": 3,
    "Running": 4,
    "ContinuePending": 5,
    "PausePending": 6,
    "Paused": 7,
}
START_TYPE_INT = {"Boot": 0, "System": 1, "Automatic": 2, "Manual": 3, "Disabled": 4}

# runPowerShellJson appends this to every command whose output it parses.
JSON_SUFFIX = " | ConvertTo-Json -Depth 5"


def dump(x: Any) -> str:
    """JSON.stringify(x, null, 2) for the ints, strings, bools, nulls, lists and objects these tools emit."""
    return json.dumps(x, indent=2, ensure_ascii=False)


def js_round(x: float) -> int:
    """JavaScript Math.round (halves round up, toward +infinity), never Python's banker's round."""
    return math.floor(x + 0.5)


def escape_ps(value: str) -> str:
    """escapePsString: a PowerShell single-quoted string only needs ' doubled."""
    return value.replace("'", "''")


def _first_pipeline_element(command: str) -> str:
    """The command up to the first | outside single quotes (where PowerShell's error caret line points)."""
    quoted = False
    for i, c in enumerate(command):
        if c == "'":
            quoted = not quoted  # a doubled '' toggles twice, so escapes need no special case
        elif c == "|" and not quoted:
            return command[:i].rstrip()
    return command.rstrip()


def ps_error_record(cmdlet: str, message: str, command: str, category: str, fqid: str) -> str:
    """The stderr text of a failing cmdlet, as WAM returns it (trimmed: no trailing newline).

    fidelity: unconfirmed (M4 traces)
    """
    return "\n".join(
        [
            f"{cmdlet} : {message}",
            "At line:1 char:1",
            f"+ {command}",
            "+ " + "~" * len(_first_pipeline_element(command)),
            f"    + CategoryInfo          : {category}",
            f"    + FullyQualifiedErrorId : {fqid}",
        ]
    )

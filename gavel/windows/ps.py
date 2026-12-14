"""The PowerShell runner (design 6.4, M4a C6): fixed scripts, JSON params, structured faults, tree kill.

Parameters are JCS JSON, base64-encoded into a single-quoted literal that the prelude decodes, so nothing a
caller passes is ever interpolated into PowerShell; strings arrive unaltered (no date coercion) on 5.1 and 7.5+. Output is always a JSON array on stdout; an error is one
`{"gavel_error": {...}}` line on stderr, classified by exception type and FullyQualifiedErrorId, never by
localised text. Imports nothing from gavel.core (contract 3): it hashes with rfc8785 and hashlib directly.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import rfc8785

Shell = Literal["powershell", "pwsh"]
PsFault = Literal["timeout", "blocked_on_input", "not_found", "script_error", "bad_output", "unavailable"]

SCRIPTS_ROOT = Path(__file__).resolve().parent / "scripts"
# The harness actions' scripts (M4b-1 D12): a separate root, so scripts_sha256() and the probes' read-only scan are
# unchanged. Only gavel/windows/actions.py runs them, and only on the guest.
ACTION_SCRIPTS_ROOT = Path(__file__).resolve().parent / "action_scripts"
SCRIPT_ID = re.compile(r"[a-z_]{1,40}")
PRELUDE = (
    "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
    "$ProgressPreference='SilentlyContinue'"
)
SHELL_ARGS = ["-NoProfile", "-NonInteractive", "-NoLogo", "-ExecutionPolicy", "Bypass", "-EncodedCommand"]
_KILL_WAIT_S = 10.0
MAX_COMMAND_LINE = 32767  # Windows' CreateProcess limit, terminating NUL included

# The decode and the $Error check sit inside the try, so a decode failure and a non-terminating error (from a
# function that ignores the caller's $ErrorActionPreference) each become a gavel_error line, never a success.
# A script that means to tolerate an error must use -ErrorAction Ignore, which does not record it in $Error.
# PowerShell 6+ ConvertFrom-Json turns ISO 8601 and /Date()/ strings into DateTime, so params are decoded with
# -DateKind String there (7.5+); a 6.x-7.4 shell without it is refused rather than handed altered strings.
_TEMPLATE = """{prelude}
try {{
$GavelJson = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{blob}'))
if ($PSVersionTable.PSVersion.Major -ge 6) {{
if (-not (Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) {{
  throw 'ConvertFrom-Json has no -DateKind: PowerShell 7.5 or later is required' }}
$GavelParams = ConvertFrom-Json -InputObject $GavelJson -DateKind String
}} else {{ $GavelParams = ConvertFrom-Json -InputObject $GavelJson }}
$Error.Clear()
$GavelOut = ConvertTo-Json -InputObject @(& {{
{body}
}}) -Depth 6 -Compress
if ($Error.Count) {{ throw $Error[0] }}
[Console]::Out.Write($GavelOut)
}} catch {{
$GavelErr = [ordered]@{{type = $_.Exception.GetType().FullName; id = [string]$_.FullyQualifiedErrorId;
  message = [string]$_.Exception.Message}}
[Console]::Error.WriteLine((ConvertTo-Json -InputObject @{{gavel_error = $GavelErr}} -Depth 3 -Compress))
exit 1
}}
exit 0
"""


@dataclass(frozen=True)
class PsResult:
    value: list | None
    fault: PsFault | None
    error: dict | None
    stderr: str
    exit_code: int | None


def _script_path(script_id: str, scripts_root: Path | None) -> Path:
    if not isinstance(script_id, str) or SCRIPT_ID.fullmatch(script_id) is None:
        raise ValueError(f"invalid script id: {script_id!r}")
    path = (scripts_root or SCRIPTS_ROOT) / f"{script_id}.ps1"
    if not path.is_file():
        raise ValueError(f"no such script: {script_id!r}")
    return path


def _script(script_id: str, params: Mapping[str, object], scripts_root: Path | None) -> str:
    body = _script_path(script_id, scripts_root).read_text(encoding="utf-8-sig")  # a BOM never enters the template
    blob = base64.b64encode(rfc8785.dumps(dict(params))).decode("ascii")
    return _TEMPLATE.format(prelude=PRELUDE, blob=blob, body=body)


def encoded_command(script_id: str, params: Mapping[str, object], scripts_root: Path | None = None) -> str:
    """The -EncodedCommand argument: base64 of the UTF-16LE script (prelude, decoded params, wrapped body)."""
    return base64.b64encode(_script(script_id, params, scripts_root).encode("utf-16-le")).decode("ascii")


def encoded_length(script_id: str, params: Mapping[str, object], *, scripts_root: Path | None) -> int:
    """The length of the -EncodedCommand argument run() would pass for these params (F9): the same encoding, pure
    (it reads the script file and runs nothing). The full command line adds the shell's path and SHELL_ARGS."""
    return len(encoded_command(script_id, params, scripts_root))


def scripts_sha256(scripts_root: Path | None = None) -> str:
    """sha256(JCS(sorted [name, sha256(bytes)])) over the *.ps1 files of the scripts directory."""
    root = scripts_root or SCRIPTS_ROOT
    pairs = sorted([p.name, hashlib.sha256(p.read_bytes()).hexdigest()] for p in root.glob("*.ps1") if p.is_file())
    return hashlib.sha256(rfc8785.dumps(pairs)).hexdigest()


def _system32() -> Path | None:
    root = os.environ.get("SystemRoot")
    return Path(root) / "System32" if root and Path(root).is_absolute() else None


def _shell_path(shell: Shell, pwsh_path: str | None) -> str | None:
    if shell == "pwsh":
        return pwsh_path if pwsh_path and Path(pwsh_path).is_absolute() else None
    system32 = _system32()
    return str(system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe") if system32 else None


def _kill_tree(pid: int) -> None:
    """Kill the runner's own child and its descendants (taskkill /T /F), by absolute path."""
    system32 = _system32()
    if system32 is None:
        return
    try:
        subprocess.run(
            [str(system32 / "taskkill.exe"), "/T", "/F", "/PID", str(pid)], check=False, timeout=_KILL_WAIT_S,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _gavel_error(stderr: str) -> dict | None:
    for line in stderr.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "gavel_error" in obj:
            err = obj["gavel_error"]
            ok = isinstance(err, dict) and all(isinstance(err.get(k), str) for k in ("type", "id", "message"))
            return {k: err[k] for k in ("type", "id", "message")} if ok else {}
    return None


def _classify(err: dict) -> PsFault:
    type_, id_ = err.get("type", ""), err.get("id", "")
    if type_ == "System.Management.Automation.PSInvalidOperationException" or "NonInteractive" in id_:
        return "blocked_on_input"
    if type_ == "System.Management.Automation.ItemNotFoundException":
        return "not_found"
    if type_ == "Microsoft.PowerShell.Commands.ServiceCommandException" and id_.startswith(
        "NoServiceFoundForGivenName"
    ):
        return "not_found"
    if type_ == "Microsoft.PowerShell.Cmdletization.Cim.CimJobException" and id_.startswith(
        "CmdletizationQuery_NotFound"
    ):
        return "not_found"
    return "script_error"


def _reject_constant(name: str) -> object:
    raise ValueError(f"non-JSON constant {name}")


def _parse(stdout: bytes) -> list | None:
    try:
        value = json.loads(stdout.decode("utf-8"), parse_constant=_reject_constant)
    except ValueError:  # UnicodeDecodeError and JSONDecodeError are both ValueErrors
        return None
    return value if isinstance(value, list) else None


def run(
    script_id: str,
    params: Mapping[str, object],
    *,
    timeout_s: float,
    shell: Shell = "powershell",
    pwsh_path: str | None = None,
    scripts_root: Path | None = None,
) -> PsResult:
    """Run a fixed script with JSON params; the result holds a value or a named fault, never both."""
    if shell not in ("powershell", "pwsh"):
        raise ValueError(f"unknown shell: {shell!r}")
    command = encoded_command(script_id, params, scripts_root)
    exe = _shell_path(shell, pwsh_path)
    if exe is None:
        return PsResult(None, "unavailable", None, "", None)
    argv = [exe, *SHELL_ARGS, command]
    if len(subprocess.list2cmdline(argv)) >= MAX_COMMAND_LINE:
        raise ValueError(f"command line for {script_id!r} exceeds the Windows limit of {MAX_COMMAND_LINE} characters")
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return PsResult(None, "unavailable", None, str(exc), None)
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        proc.kill()
        try:
            _, err = proc.communicate(timeout=_KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            err = b""
        return PsResult(None, "timeout", None, (err or b"").decode("utf-8", errors="replace"), None)
    stderr = (err or b"").decode("utf-8", errors="replace")
    error = _gavel_error(stderr)
    if error is not None:
        return PsResult(None, _classify(error), error or None, stderr, proc.returncode)
    if proc.returncode != 0:
        return PsResult(None, "script_error", None, stderr, proc.returncode)
    value = _parse(out or b"")
    if value is None:
        return PsResult(None, "bad_output", None, stderr, proc.returncode)
    return PsResult(value, None, None, stderr, proc.returncode)

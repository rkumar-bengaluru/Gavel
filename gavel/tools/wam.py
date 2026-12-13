"""The pinned windows-admin-mcp build (M4a C7, C8): its identity, the checkout check and the config Gavel writes.

WAM is fingerprinted by its build identity, never by its paths: the pinned commit, the hash of its built dist/,
the MCP SDK and zod versions in its node_modules, node's major version and the hash of the config Gavel gives it
(without the audit path). `check_wam_checkout` runs two git reads and reads files; it launches nothing.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from gavel.core.canon import sha256_hex

GIT_TIMEOUT_S = 30.0
CONFIG_NAME = "wam-config.json"
AUDIT_NAME = "wam-audit.jsonl"


@dataclass(frozen=True)
class WamPin:
    package: str
    commit: str  # 40 hex
    dist_sha256: str  # sha256(JCS(sorted [relpath, sha256(bytes)] over dist/**))
    sdk_version: str  # node_modules/@modelcontextprotocol/sdk/package.json
    zod_version: str  # node_modules/zod/package.json


# Local branch gavel/pin-m4a of the owner's fork: master 35b2c93 with fix/scheduler-create-input-validation and
# then fix/powershell-and-safety-bugs merged (owner, 2026-12-12), built with `npm run build` (tsc) from an empty dist/.
WAM_PIN = WamPin(
    package="windows-admin-mcp@1.1.0",
    commit="13afa1b779710929864e91de938906aa426cfa85",
    dist_sha256="a20f3162ca2979ceb80aa2b42e889ffa17f1e093abdf535ba5d65ced56258ef8",
    sdk_version="1.32.2",
    zod_version="4.6.7",
)

# WAM's DEFAULT_CONFIG (src/config.ts at WAM_PIN.commit). Gavel writes it whole, so no WAM-side default decides
# the policy; it sets requireConfirmation and an absolute audit path on top (C7).
_WAM_DEFAULTS: dict = {
    "modules": {
        "services": True, "events": True, "scheduler": True, "processes": True, "network": True,
        "diagnostics": True, "safety": True, "observability": True,
    },
    "safety": {
        "requireConfirmation": True,
        "confirmationTimeoutMs": 300_000,
        "blocklist": ["TrustedInstaller", "lsass", "csrss", "wininit", "smss", "services", "winlogon", "svchost"],
        "allowlist": [],
    },
    "limits": {"maxProcessesToKill": 5, "maxEventsToReturn": 500, "maxBulkOperations": 20, "powershellTimeoutMs": 120_000},
    "audit": {"enabled": True, "path": "./windows-admin-mcp-audit.jsonl", "maxSizeMB": 50},
}


class WamCheckoutError(Exception):
    """The WAM checkout is not the pinned build; the message starts with the named mismatch."""


def dist_sha256(dist: Path) -> str:
    """sha256(JCS(sorted [relpath, sha256(bytes)])) over every file under `dist`, relpaths with forward slashes."""
    pairs = sorted([p.relative_to(dist).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()]
                   for p in dist.rglob("*") if p.is_file())
    return sha256_hex(pairs)


def _git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, encoding="utf-8",
                              errors="replace", timeout=GIT_TIMEOUT_S, check=False)
    except FileNotFoundError:
        raise WamCheckoutError("git unavailable: git not found") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WamCheckoutError(f"git unavailable: {exc}") from None
    if proc.returncode != 0:
        detail = (proc.stderr.strip().splitlines() or [f"exit {proc.returncode}"])[0]
        raise WamCheckoutError(f"git unavailable: git {args[0]}: {detail}")
    return proc.stdout


def _dirty(porcelain_z: str) -> list[str]:
    """The paths `git status --porcelain -z` reports, except untracked *.jsonl files (WAM's audit logs). Entries
    are "XY path"; a rename or copy (R or C in XY) is followed by its old path as a field of its own, with no
    "XY " prefix, which is reported whole."""
    out: list[str] = []
    fields = iter(filter(None, porcelain_z.split("\0")))
    for entry in fields:
        status, path = entry[:2], entry[3:]
        if not (status == "??" and path.endswith(".jsonl")):
            out.append(path)
        if ("R" in status or "C" in status) and (old := next(fields, None)) is not None:
            out.append(old)
    return out


def _version(root: Path, package: str, field: str) -> str:
    path = root / "node_modules" / package / "package.json"
    try:
        version = json.loads(path.read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WamCheckoutError(f"{field} unreadable: {path}: {exc}") from None
    if not isinstance(version, str):
        raise WamCheckoutError(f"{field} unreadable: {path}: version is not a string")
    return version


def check_wam_checkout(root: Path, pin: WamPin = WAM_PIN) -> None:
    """Refuse a checkout that is not the pinned build (C8): another HEAD, a dirty tree, an empty or rebuilt dist/,
    or other SDK or zod versions. Git must be present and succeed: a git failure refuses too (fail closed)."""
    root = Path(root)
    head = _git(root, "rev-parse", "HEAD").strip()
    if head != pin.commit:
        raise WamCheckoutError(f"HEAD {head} is not the pinned {pin.commit}")
    if dirty := _dirty(_git(root, "status", "--porcelain", "-z")):
        raise WamCheckoutError(f"dirty: {', '.join(dirty)}")
    dist = root / "dist"
    if not dist.is_dir() or not any(p.is_file() for p in dist.rglob("*")):
        raise WamCheckoutError("empty dist/")
    if not (dist / "index.js").is_file():
        raise WamCheckoutError("missing dist/index.js")
    if (got := dist_sha256(dist)) != pin.dist_sha256:
        raise WamCheckoutError(f"dist_sha256 {got} is not the pinned {pin.dist_sha256}")
    for package, field, want in (("@modelcontextprotocol/sdk", "sdk_version", pin.sdk_version),
                                 ("zod", "zod_version", pin.zod_version)):
        if (got := _version(root, package, field)) != want:
            raise WamCheckoutError(f"{field} {got} is not the pinned {want}")


def wam_config(audit_path: Path) -> dict:
    """WAM's defaults with confirmation on and the audit log at `audit_path`."""
    config = copy.deepcopy(_WAM_DEFAULTS)
    config["safety"]["requireConfirmation"] = True
    config["audit"]["path"] = str(audit_path)
    return config


def config_sha256() -> str:
    """The portable launch fact: the config's hash without audit.path (an environment fact)."""
    config = wam_config(Path(AUDIT_NAME))
    del config["audit"]["path"]
    return sha256_hex(config)


def write_wam_config(state_dir: Path) -> Path:
    """Write `state_dir/wam-config.json` (C7); the audit path is absolute: `state_dir/wam-audit.jsonl`."""
    state = Path(state_dir).resolve()
    state.mkdir(parents=True, exist_ok=True)
    path = state / CONFIG_NAME
    text = json.dumps(wam_config(state / AUDIT_NAME), indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def resolve_node() -> tuple[str, int]:
    """node.exe resolved once to an absolute path, and its major version (`node --version` is v<major>.…)."""
    node = shutil.which("node")
    if not node or not Path(node).is_absolute():
        raise ValueError("node not found on PATH")
    if Path(node).suffix.lower() != ".exe":  # a .cmd/.bat shim would hold the pipe open: no real EOF (C7)
        raise ValueError(f"node resolves to {node}, not node.exe")
    try:
        out = subprocess.run([node, "--version"], capture_output=True, encoding="utf-8", errors="replace",
                             timeout=GIT_TIMEOUT_S, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"node --version failed: {exc}") from None
    if not (m := re.fullmatch(r"v(\d+)\.\d+\.\d+", out)):
        raise ValueError(f"node --version gave {out[:40]!r}, not v<major>.<minor>.<patch>")
    return node, int(m.group(1))

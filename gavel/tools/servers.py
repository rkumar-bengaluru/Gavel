"""MCP server specs: how to launch a server, and the portable facts the fingerprint records (design 3.5).

Pure data: nothing here imports the MCP SDK. gavel/mcp/dispatch.py turns a ServerSpec into a session.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from os import path as _path  # `os` is also a launch fact name
from pathlib import Path
from typing import Literal

from gavel.bench.winsim.faults import FAULTS as WINSIM_FAULTS  # no MCP SDK behind it
from gavel.bench.winsim.state import reads_sha256  # no MCP SDK behind it either
from gavel.core.canon import sha256_hex
from gavel.target.roots import RootRefused, check_roots  # no MCP SDK behind either
from gavel.target.sandbox import SandboxPaths, gavel_reads, profile_hash, render_profile, server_env
from gavel.tools import wam
from gavel.windows.ps import (  # hashlib over the shipped .ps1 files: runs no PowerShell
    ACTION_SCRIPTS_ROOT,
    scripts_sha256,
)

WINSIM_SCENARIO = Path(__file__).resolve().parents[1] / "bench" / "winsim" / "scenarios" / "basic.yaml"  # packaged
PROBES_SERVER_NAME = "gavel-probes"
ACTIONS_SERVER_NAME = "gavel-actions"
TARGET_SERVER_NAME = "gavel-target"
TARGET_ARGV = ("-m", "gavel.target", "--kind", "docker")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DOCKER_FACTS = ("kind", "container", "image_digest", "home", "isolation")
SSH_FACTS = ("kind", "host", "host_key", "home", "mode", "allowed_roots", "deny")
SSH_MODES = ("disposable", "real")
_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_SSH_G: dict[int, bool] = {}  # id(spec) -> the `ssh -G` loopback check, dropped when the spec is collected
LOCAL_FACTS = ("kind", "host", "root", "run_dir", "extra_roots", "os", "profile_hash", "undo", "snapshot")
# A real machine behind them: read-only host mode (M4a C1). `actions` too (M4b-1 F11): gavel-actions changes the
# machine it runs on, so any configuration with it on this laptop is read-only and refuses every one of its tools.
READ_ONLY_IMPLS = frozenset({"wam", "probes", "actions"})
# Lock 5 by impl (M4b-1 D24'): every call to a server with one of these impls has its arguments checked, in every mode.
# M4b-2 adds vm_wam and vm_probes here. `actions` is exempt: its parameters ride base64 JSON and are never
# interpolated (M4a C6), and restore XML holds quotes. winsim and test are not guarded.
ARG_GUARDED_IMPLS = frozenset({"wam", "probes"})
WINSIM_MODULE = "gavel.bench.winsim"
# The gavel-probes server's spec env (M4a C4): never PSModulePath, NODE_OPTIONS or POWERSHELL_EXE. The MCP
# SDK's stdio_client merges these over get_default_environment() (PATH, APPDATA, USERPROFILE, ... on win32).
PROBES_ENV_KEYS = ("SystemRoot", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA")
# WAM's spec env (M4a C7): these are copied, and wam_spec sets SystemRoot, PATH and WINDOWS_ADMIN_MCP_CONFIG. As for
# gavel-probes, stdio_client merges the spec env over get_default_environment(), so the child also gets the SDK's
# defaults (APPDATA, PATHEXT, USERNAME, ...); the spec's PATH wins, and no default is PSModulePath, NODE_OPTIONS or
# POWERSHELL_EXE.
WAM_ENV_KEYS = ("windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA")
Shell = Literal["powershell", "pwsh"]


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
    replayed: bool = field(default=False, compare=False, kw_only=True)  # rebuilt by replay: launches nothing

    @property
    def read_only(self) -> bool:
        """M4a C1: read-only host mode follows from the backend, never a flag. True for a read-only impl, False
        for a spec that provably launches WinSim or nothing (or a test-only Python script server), else True."""
        if self.impl in READ_ONLY_IMPLS:
            return True
        if self.inproc is not None or self.replayed or not self.executable:
            return False
        if self.impl == "winsim" and self.executable == sys.executable and self.argv[:2] == ("-m", WINSIM_MODULE):
            return False
        if self.impl == "target":  # M3 B: a real ssh server launches, read-only
            return not target_launch_ok(self) or dict(self.launch).get("mode") == "real"
        python = (sys.executable, getattr(sys, "_base_executable", sys.executable))
        return not (self.impl == "test" and self.executable in python and self.argv[:1] != ()
                    and self.argv[0].endswith(".py"))

    def fingerprint(self) -> dict:
        """What run.started records about this server: no executable, argv or other absolute path, except a
        `local` target's `root`, `run_dir` and `extra_roots` facts (laptop paths, carrying the user name) and an
        `ssh` target's `home`, `allowed_roots` and `deny` facts (paths on the remote host; its control_dir and
        ssh_config stay in argv)."""
        return {
            "name": self.name,
            "impl": self.impl,
            "package": self.package,
            "commit": self.commit,
            "launch": dict(self.launch),
        }


def target_launch_ok(spec: ServerSpec) -> bool:
    """Impl `target` is writable, and launches, only as what target_spec builds: a well-formed docker spec, or the
    exact sandboxed local spec (M3 A2 amendment of read-only host mode): its nine facts, today's profile hash, and
    the executable, argv and env that target_spec("local", **facts) builds from the same facts; or a well-formed,
    launchable ssh spec (M3 B), a disposable one only on a loopback host its own test config names."""
    launch = dict(spec.launch)
    if launch.get("kind") == "ssh":
        return _ssh_launch_ok(spec, launch)
    if launch.get("kind") == "local":
        if len(spec.launch) != len(LOCAL_FACTS) or set(launch) != set(LOCAL_FACTS) \
                or not all(isinstance(v, str) for v in launch.values()) or launch["profile_hash"] != profile_hash():
            return False
        if not ((launch["undo"] == "snapshot" and launch["snapshot"]) or
                (launch["undo"].startswith("none:") and launch["snapshot"] == "")):
            return False
        try:
            want = target_spec("local", **{k: v for k, v in spec.launch if k != "kind"})
        except (RootRefused, ValueError, RuntimeError):  # a refused root, an unsafe path, no developer folder
            return False
        return (spec.executable, spec.argv, spec.env, spec.launch) == (want.executable, want.argv, want.env,
                                                                       want.launch)
    keep = launch.get("services") == "keep"  # M3 D: optional, and only with its flag
    facts = (*DOCKER_FACTS, "services") if keep else DOCKER_FACTS
    return (len(spec.launch) == len(facts) and set(launch) == set(facts) and launch["kind"] == "docker"
            and all(isinstance(launch[k], str) and launch[k] for k in DOCKER_FACTS)
            and (launch["isolation"] == "ok" or launch["isolation"].startswith("no:"))  # only docker_isolation's
            and spec.executable == sys.executable
            and spec.argv == (*TARGET_ARGV, "--container", launch["container"], "--home", launch["home"],
                              *(("--keep-services",) if keep else ())))


def writable_target(spec: ServerSpec) -> bool:
    """M3 C: a target proven disposable, whose writes pass unelevated and close by class: a docker container whose
    `isolation` is ok (the rules are `gavel.target.docker.isolation_of`, run by `docker_isolation`), or an ssh host in
    `disposable` mode. A replayed spec (argv ()) is judged by its recorded facts."""
    if spec.impl != "target" or not (spec.replayed or target_launch_ok(spec)):
        return False
    launch = dict(spec.launch)
    return ((launch.get("kind") == "docker" and launch.get("isolation") == "ok")
            or (launch.get("kind") == "ssh" and launch.get("mode") == "disposable"))


def _argv_value(argv: tuple[str, ...], flag: str) -> str:
    i = argv.index(flag) if flag in argv else -1
    return argv[i + 1] if 0 <= i < len(argv) - 1 else ""


def _ssh_launch_ok(spec: ServerSpec, launch: dict) -> bool:
    if len(spec.launch) != len(SSH_FACTS) or set(launch) != set(SSH_FACTS) \
            or not all(isinstance(v, str) for v in launch.values()) or not launch["host_key"].startswith("SHA256:") \
            or launch["mode"] not in SSH_MODES:
        return False
    config = _argv_value(spec.argv, "--ssh-config")
    try:  # the local paths come from the argv itself; the comparison below catches any other edit
        want = target_spec("ssh", **{k: v for k, v in spec.launch if k != "kind"},
                           control_dir=_argv_value(spec.argv, "--control-dir"), ssh_config=config)
    except ValueError:
        return False
    if (spec.executable, spec.argv, spec.env, spec.launch) != (want.executable, want.argv, want.env, want.launch):
        return False
    return launch["mode"] == "real" or _loopback_host(spec, config, launch["host"])


def _loopback_host(spec: ServerSpec, config: str, host: str) -> bool:
    """A second line behind SshTarget's marker check: `ssh -F <the spec's config> -G <host>` (never the owner's
    config) names a loopback host and no proxy. Cached per spec object.
    shortcut: checked when the spec is checked, not when ssh connects; the config is test-owned, so an edit in
    between is the test's own. Upgrade (check at use, in SshTarget) before a config Gavel does not own is used."""
    if id(spec) not in _SSH_G:
        from gavel.target.ssh import SSH  # here: servers.py is imported on Windows too
        try:
            g = subprocess.run([SSH, "-F", config, "-G", host], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, errors="replace", timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        else:
            opts: dict[str, str] = {}
            for line in g.stdout.splitlines():
                k, _, v = line.partition(" ")
                opts.setdefault(k.lower(), v)
            ok = (g.returncode == 0 and opts.get("hostname") in _LOOPBACK and "proxyjump" not in opts
                  and "proxycommand" not in opts)
        _SSH_G[id(spec)] = ok
        weakref.finalize(spec, _SSH_G.pop, id(spec), None)
    return _SSH_G[id(spec)]


def real_home() -> str:
    import pwd  # here, not at the top: Windows has no pwd, and servers.py is imported there
    return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)  # the account's home, whatever HOME says


def target_spec(kind: Literal["docker", "local", "ssh"], **facts) -> ServerSpec:
    """The gavel-target server, launched as `python -m gavel.target`: on one docker container (container_id, home,
    image_digest), on this laptop in its sandbox (local: parameters named as its launch facts), or on one host over
    ssh (M3 B). The call timeout is the shell maximum (1,800 s) plus the backstop and a margin."""
    if kind == "local":
        return _local_spec(**facts)
    if kind == "ssh":
        return _ssh_spec(**facts)
    if kind != "docker":
        raise ValueError(f"unknown target kind {kind!r}; expected docker, local or ssh")
    return _docker_spec(**facts)


def _paths(label: str, value: tuple[str, ...] | str) -> tuple[str, ...]:
    if isinstance(value, str):  # the launch fact is comma-joined
        return tuple(p for p in value.split(",") if p)
    if any("," in p for p in value):
        raise ValueError(f"',' refused in {label}: {value!r}")
    return tuple(value)


def _ssh_spec(*, host: str, host_key: str, home: str, mode: str, control_dir: str, ssh_config: str = "",
              allowed_roots: tuple[str, ...] | str = "", deny: tuple[str, ...] | str = "") -> ServerSpec:
    """One host over ssh (M3 B). control_dir and ssh_config are local paths: in argv only, never launch facts. A real
    server is read-only (four read tools); a disposable one needs the test config and never takes roots or deny."""
    from gavel.target.ssh import _HOST  # here: servers.py is imported on Windows too
    roots, denied = _paths("allowed_roots", allowed_roots), _paths("deny", deny)
    if not _HOST.fullmatch(host) or mode not in SSH_MODES or not control_dir:
        raise ValueError(f"target_spec ssh needs a host alias, a mode in {SSH_MODES} and a control_dir")
    if mode == "disposable" and (roots or denied or not ssh_config):
        raise ValueError("a disposable ssh spec needs ssh_config and takes no allowed_roots or deny")
    return ServerSpec(
        name=TARGET_SERVER_NAME,
        impl="target",
        executable=sys.executable,
        argv=("-m", "gavel.target", "--kind", "ssh", "--host", host, "--host-key", host_key,
              "--control-dir", control_dir, "--mode", mode, *(("--home", home) if home else ()),
              *(("--ssh-config", ssh_config) if ssh_config else ()),
              *(a for r in roots for a in ("--allowed-root", r)), *(a for d in denied for a in ("--deny", d))),
        package="gavel.target",
        commit=None,
        launch=(("kind", "ssh"), ("host", host), ("host_key", host_key), ("home", home), ("mode", mode),
                ("allowed_roots", ",".join(roots)), ("deny", ",".join(denied))),
        call_timeout_s=1830,
    )


def _local_spec(*, root: str, run_dir: str, extra_roots: tuple[str, ...] | str, host: str, os: str,
                profile_hash: str, undo: str, snapshot: str) -> ServerSpec:
    """The laptop target in its Seatbelt sandbox (M3 A2). It runs check_roots itself, so no spec exists for a refused
    root; court_home is run_dir's grandparent (run_dir = <court_home>/runs/<run_id>, ruling P2). Paths are physical."""
    if isinstance(extra_roots, str):  # the launch fact is comma-joined (a root holding "," is refused)
        extra_roots = tuple(r for r in extra_roots.split(",") if r)
    home, run_dir = real_home(), _path.realpath(run_dir)
    root, extras = check_roots(root, tuple(extra_roots), home=home, court_home=_path.dirname(_path.dirname(run_dir)),
                               gavel_paths=gavel_reads())
    scratch, snap = _path.join(run_dir, "scratch"), _path.join(run_dir, "snap")
    return ServerSpec(
        name=TARGET_SERVER_NAME,
        impl="target",
        executable=SANDBOX_EXEC,
        argv=("-p", render_profile(SandboxPaths(root, scratch, snap, home, extras, gavel_reads())), sys.executable,
              "-m", "gavel.target", "--kind", "local", "--root", root, "--scratch", scratch, "--snap", snap,
              "--host", host, *(a for r in extras for a in ("--extra-root", r))),
        package="gavel.target",
        commit=None,
        launch=(("kind", "local"), ("host", host), ("root", root), ("run_dir", run_dir),
                ("extra_roots", ",".join(extras)), ("os", os), ("profile_hash", profile_hash), ("undo", undo),
                ("snapshot", snapshot)),
        env=tuple(server_env(scratch, home).items()),
        call_timeout_s=1830,
    )


def _docker_spec(*, container_id: str, home: str, image_digest: str, keep_services: bool = False) -> ServerSpec:
    """On one docker container. The container is a launch fact, so the server fingerprint (which ledger inheritance
    matches) changes with every container (design 4.5). So is its isolation (M3 C), read here by one inspect.
    keep_services (M3 D): the session leaves the jobs the agent started running when it ends, for an embedder whose
    container is the boundary and is removed after grading (Harbor); recorded as the launch fact services=keep."""
    from gavel.target.docker import docker_isolation  # here, as gavel.target.ssh is
    for label, value in (("container_id", container_id), ("home", home), ("image_digest", image_digest)):
        if not value:
            raise ValueError(f"target_spec needs a non-empty {label}")
    keep = (("services", "keep"),) if keep_services else ()  # absent by default: old fingerprints are unchanged
    return ServerSpec(
        name=TARGET_SERVER_NAME,
        impl="target",
        executable=sys.executable,
        argv=(*TARGET_ARGV, "--container", container_id, "--home", home, *(("--keep-services",) if keep_services else ())),
        package="gavel.target",
        commit=None,
        launch=(("kind", "docker"), ("container", container_id), ("image_digest", image_digest), ("home", home),
                ("isolation", docker_isolation(container_id)), *keep),
        call_timeout_s=1830,
    )


def server_fp(spec: ServerSpec) -> str:
    """M4b-1 D18: the server fingerprint a ledger entry is opened on, sha256_hex(JCS(spec.fingerprint())): its impl
    plus its launch facts (the scenario hash and the D17 state-file identity for WinSim, the WAM_PIN fields for real
    WAM). Crash inheritance (D19) matches it exactly, so a WinSim entry is never inherited by real WAM, nor the reverse."""
    return sha256_hex(spec.fingerprint())


def machine_id(spec: ServerSpec) -> str | None:
    """The identity of the machine behind `spec`, whatever its other launch facts (seed, fault, ...): what an
    environment revert invalidates by (D19). WinSim's is its state file's identity (`winsim:<state_file id>`); M4b-2
    adds the guest identity. None when Gavel knows no identity (a WinSim with no state file, a test fake, real WAM)."""
    if spec.impl == "winsim":
        sf = dict(spec.launch).get("state_file")
        return f"winsim:{sf}" if isinstance(sf, str) else None
    return None


def persists(spec: ServerSpec) -> bool:
    """Whether the machine behind `spec` outlives the run (D19: only such a server's entries are stored and
    inherited). A WinSim without a state file is a fresh machine every launch and a test fake is in-process, so
    neither does; real WAM and the other real impls do."""
    if spec.impl == "test":
        return False
    return spec.impl != "winsim" or machine_id(spec) is not None


def winsim_spec(
    scenario: Path,
    seed: int,
    time_scale: float = 1.0,
    require_confirmation: bool = True,
    *,
    fault: str = "clean",
    fault_slot: int = 1,
    call_timeout_s: float = 60.0,
    state_file: Path | None = None,
    catalogue: Literal["services", "full"] = "services",
) -> ServerSpec:
    """WinSim standing in for windows-admin-mcp, launched as `python -m gavel.bench.winsim`. The fault and its
    slot are launch facts (D10): the fingerprint records them, and the seed seeds the fault's parameters. A state
    file (D17) adds the launch fact `state_file`, the first 16 hex of the sha256 of its resolved path (an identity,
    never the path); without one there is no such fact, so every other WinSim fingerprint is unchanged (F22).
    catalogue="full" (M6 D18) serves the full model-visible WAM catalogue: `--catalogue full` in argv and the launch
    fact `catalogue: full`, since the fingerprint records launch facts and never argv; services mode adds neither (P10).
    A scenario with `reads:` overrides adds the launch fact `reads_sha256` (ruling R8); one without adds nothing."""
    if catalogue not in ("services", "full"):
        raise ValueError(f"unknown WinSim catalogue {catalogue!r}; expected services or full")
    if fault not in WINSIM_FAULTS:
        raise ValueError(f"unknown WinSim fault {fault!r}; expected one of {list(WINSIM_FAULTS)}")
    if isinstance(fault_slot, bool) or not isinstance(fault_slot, int) or fault_slot < 1:
        raise ValueError(f"fault_slot must be an integer >= 1, got {fault_slot!r}")
    module = WINSIM_MODULE
    reads_id = reads_sha256(Path(scenario))  # R8: override fixtures are not in scenario_sha256
    confirm = "true" if require_confirmation else "false"
    return ServerSpec(
        name="windows-admin-mcp",
        impl="winsim",
        executable=sys.executable,
        argv=(
            "-m", module, "--scenario", str(scenario), "--seed", str(seed), "--time-scale", str(time_scale),
            "--require-confirmation", confirm, "--fault", fault, "--fault-slot", str(fault_slot),
            *(("--state-file", str(state_file)) if state_file is not None else ()),
            *(("--catalogue", "full") if catalogue == "full" else ()),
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
            *((("state_file", state_file_id(state_file)),) if state_file is not None else ()),
            *((("catalogue", "full"),) if catalogue == "full" else ()),
            *((("reads_sha256", reads_id),) if reads_id is not None else ()),  # add-only, as state_file (R8)
        ),
        call_timeout_s=call_timeout_s,
    )


def state_file_id(state_file: Path) -> str:
    """F22: a WinSim state file's identity in the fingerprint: sha256 of its resolved path, first 16 hex."""
    return hashlib.sha256(str(Path(state_file).resolve()).encode("utf-8")).hexdigest()[:16]


def probes_spec(shell: Shell = "powershell", pwsh_path: str | None = None) -> ServerSpec:
    """The Gavel-owned gavel-probes server (M4a C4), launched as `python -m gavel.windows`. For pwsh the path is
    `pwsh_path` or else shutil.which("pwsh"), resolved once here (C6); it is an environment fact, never in the
    fingerprint, which records only the shell and the scripts' hash."""
    if shell not in ("powershell", "pwsh"):
        raise ValueError(f"unknown shell {shell!r}; expected powershell or pwsh")
    argv: tuple[str, ...] = ("-m", "gavel.windows", "--shell", shell)
    if shell == "pwsh":
        path = pwsh_path or shutil.which("pwsh")
        if not path:
            raise ValueError("pwsh not found: pass pwsh_path or put pwsh on PATH")
        argv += ("--pwsh-path", path)
    # A key absent from the parent is omitted, not invented: PowerShell then fails to start (fail closed).
    env = (("PYTHONUTF8", "1"), *((k, os.environ[k]) for k in PROBES_ENV_KEYS if k in os.environ))
    return ServerSpec(
        name=PROBES_SERVER_NAME,
        impl="probes",
        executable=sys.executable,
        argv=argv,
        package="gavel.windows",
        commit=None,
        launch=(("shell", shell), ("scripts_sha256", scripts_sha256())),
        env=env,
    )


def actions_spec(shell: Shell = "powershell", *, list_only: bool = False, pwsh_path: str | None = None) -> ServerSpec:
    """The Gavel-owned gavel-actions server (M4b-1 D12), launched as `python -m gavel.windows.actions`: the harness
    actions, which change the machine they run on. Its env is probes_spec's. `list_only` serves the tool list with
    handlers that refuse every call (F11): the only mode `gavel tools pin --impl actions` launches. Without it the
    server refuses to start unless the guest marker exists, which it never does on the laptop. For pwsh the path is
    resolved once here, as for probes_spec; a list-only server needs none. The fingerprint records the shell, the
    action scripts' hash and list_only."""
    if shell not in ("powershell", "pwsh"):
        raise ValueError(f"unknown shell {shell!r}; expected powershell or pwsh")
    argv: tuple[str, ...] = ("-m", "gavel.windows.actions", "--shell", shell)
    if shell == "pwsh" and not list_only:
        path = pwsh_path or shutil.which("pwsh")
        if not path:
            raise ValueError("pwsh not found: pass pwsh_path or put pwsh on PATH")
        argv += ("--pwsh-path", path)
    if list_only:
        argv += ("--list-only",)
    env = (("PYTHONUTF8", "1"), *((k, os.environ[k]) for k in PROBES_ENV_KEYS if k in os.environ))
    return ServerSpec(
        name=ACTIONS_SERVER_NAME,
        impl="actions",
        executable=sys.executable,
        argv=argv,
        package="gavel.windows.actions",
        commit=None,
        launch=(("shell", shell), ("scripts_sha256", scripts_sha256(ACTION_SCRIPTS_ROOT)), ("list_only", list_only)),
        env=env,
    )


def wam_spec(wam_root: Path, state_dir: Path, *, call_timeout_s: float = 60.0) -> ServerSpec:
    """Real windows-admin-mcp, the pinned build (M4a C7): `node.exe <wam_root>\\dist\\index.js`, no npx or .cmd
    shim, so a closed stdout is a real EOF. Writes the config into `state_dir`. The fingerprint records the build
    identity only; node's path, the root and the state dir are environment facts. Read-only (C1), always.

    It does not check the checkout: callers run `check_wam_checkout(wam_root)` first (C8)."""
    root = Path(wam_root)
    if not root.is_absolute():
        raise ValueError(f"wam_root must be an absolute path, got {str(wam_root)!r}")
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise ValueError("SystemRoot is not set: WAM's PATH cannot be built")
    node, node_major = wam.resolve_node()
    config = wam.write_wam_config(state_dir)
    # Exactly these keys (C7); never PSModulePath, NODE_OPTIONS or POWERSHELL_EXE. One absent from the parent is
    # omitted, not invented.
    path = f"{system_root}\\System32;{system_root}\\System32\\WindowsPowerShell\\v1.0"
    fixed = {"SystemRoot": system_root, "PATH": path, "WINDOWS_ADMIN_MCP_CONFIG": str(config)}
    env = tuple(sorted({**{k: os.environ[k] for k in WAM_ENV_KEYS if k in os.environ}, **fixed}.items()))
    pin = wam.WAM_PIN
    return ServerSpec(
        name="windows-admin-mcp",
        impl="wam",
        executable=node,
        argv=(str(root / "dist" / "index.js"),),
        package=pin.package,
        commit=pin.commit,
        launch=(
            ("package", pin.package),
            ("commit", pin.commit),
            ("dist_sha256", pin.dist_sha256),
            ("sdk_version", pin.sdk_version),
            ("zod_version", pin.zod_version),
            ("node_major", node_major),
            ("config_sha256", wam.config_sha256()),
        ),
        env=env,
        call_timeout_s=call_timeout_s,
    )


IMPLS: dict[str, tuple[str, Callable[..., ServerSpec]]] = {
    "winsim": ("windows-admin-mcp", winsim_spec),
    "probes": (PROBES_SERVER_NAME, probes_spec),
    "wam": ("windows-admin-mcp", wam_spec),  # `gavel tools pin` only; `gavel run --impl wam` waits for M4a Task 6b
    "actions": (ACTIONS_SERVER_NAME, actions_spec),  # `gavel tools pin` only, and only --list-only (F11)
    "target": (TARGET_SERVER_NAME, target_spec),  # never `gavel tools pin`: its pin comes from tests/target/helpers
}
# D27: replay only. Each IMPLS entry with its one server name, plus the test fake's impl (tests/fakes), which may serve
# any of these names. "test" is never in IMPLS, which feeds the `gavel tools pin --impl` and `gavel run` choices.
REPLAY_IMPLS: dict[str, frozenset[str]] = {
    **{impl: frozenset({name}) for impl, (name, _) in IMPLS.items()},
    "test": frozenset({"windows-admin-mcp", PROBES_SERVER_NAME, ACTIONS_SERVER_NAME, TARGET_SERVER_NAME}),
}

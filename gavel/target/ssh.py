"""SshTarget: one system `ssh` per call over a ControlMaster connection; nothing of Gavel is installed on the host.

Host trust is the system ssh's own: BatchMode, StrictHostKeyChecking, the host in known_hosts. Gavel never opens a
key file; it only asks `ssh -G` and `ssh-keygen -F` which known host key the connection will be checked against."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import stat
import subprocess

from gavel.target.base import TargetGone
from gavel.target.remote import RemoteTarget

SSH = "/usr/bin/ssh"
SSH_KEYGEN = "/usr/bin/ssh-keygen"
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SUN_PATH = 104  # macOS sockaddr_un.sun_path, with its NUL
_START_TIMEOUT_S = 30


def _posix_shell(name: str) -> bool:
    return os.path.basename(name) in {"sh", "bash", "dash", "zsh"}


def _check_control_dir(d: str) -> None:
    st = os.lstat(d)  # raises if missing
    if not stat.S_ISDIR(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o700 or st.st_uid != os.getuid():
        raise ValueError(f"control_dir must be a real folder of mode 0700 owned by you: {d}")
    if "%" in d:
        raise ValueError(f"control_dir must not contain %: {d}")
    # ssh binds <ControlPath>.<16 random chars> first, then links it to <dir>/m
    if len(os.fsencode(d)) + 2 + 17 > _SUN_PATH - 1:
        raise ValueError(f"control_dir too long for the {_SUN_PATH}-byte socket path limit: {d}")


def _known_key(g_output: str) -> str:
    """From `ssh -G` output: the fingerprint of the known host key ssh will check against (ED25519 first)."""
    opts: dict[str, str] = {}
    for line in g_output.splitlines():
        k, _, v = line.partition(" ")
        opts.setdefault(k, v)
    alias = opts.get("hostkeyalias", "none")
    name = alias if alias != "none" else (
        opts["hostname"] if opts.get("port", "22") == "22" else f"[{opts['hostname']}]:{opts['port']}")
    files = [os.path.expanduser(f) for k in ("userknownhostsfile", "globalknownhostsfile")
             for f in opts.get(k, "").split()]
    found: list[tuple[str, str]] = []  # (key type, fingerprint)
    for f in files:
        out = subprocess.run([SSH_KEYGEN, "-l", "-F", name, "-f", f], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, errors="replace", timeout=_START_TIMEOUT_S,
                             check=False).stdout
        marker = ""
        for line in out.splitlines():
            if line.startswith("#"):
                marker = line.rstrip().rsplit(" ", 1)[-1]
                continue
            if marker == "CA":
                raise TargetGone("host trusted by a certificate authority: not supported in M3")
            fields = line.split()
            if marker != "REVOKED" and len(fields) >= 3:
                found.append((fields[1], fields[2]))
    if not found:
        raise TargetGone("host not in known_hosts")
    return next((fp for kt, fp in found if kt == "ED25519"), found[0][1])


class SshTarget(RemoteTarget):
    kind = "ssh"

    def __init__(self, host: str, home: str | None, *, control_dir: str, ssh_config: str | None = None,
                 disposable: bool = False):
        if not isinstance(host, str) or not _HOST.fullmatch(host):
            raise ValueError(f"bad ssh host alias: {host!r}")
        try:
            _check_control_dir(control_dir)
        except OSError as e:
            raise ValueError(f"control_dir: {e}") from None
        self.host, self.control_dir, self._config = host, control_dir, ssh_config
        self.identity = {"host_key": self._host_key(), "alias": host}
        try:  # from here a master may exist: a refused start-up never leaves it running
            self._start(home, disposable)
        except BaseException:
            self._exit_master()
            raise

    def _start(self, home: str | None, disposable: bool) -> None:
        shell = self._run("printenv SHELL").stdout.strip().rsplit("\n", 1)[-1]
        if not _posix_shell(shell):
            raise TargetGone(f"remote login shell is not POSIX: {shell}")
        script = '[ -d "${1:-$HOME}" ] && readlink -f -- "${1:-$HOME}" || echo; uname -a'
        lines = self._run(shlex.join(["/bin/sh", "-c", script, "gavel", home or ""])).stdout.split("\n")
        if len(lines) != 3 or lines[2] or (lines[0] and not lines[0].startswith("/")):
            raise TargetGone("remote start-up files print output")  # would corrupt every snippet's status line
        if not lines[0]:
            raise TargetGone(f"home folder not found: {home or '$HOME'}")
        self.home, self.identity["uname"] = lines[0], lines[1]
        self.disposable = False
        if disposable:
            marker = self._run("stat -c %U:%F /etc/gavel-disposable").stdout.strip()
            if not lines[1].startswith("Linux ") or marker not in ("root:regular file", "root:regular empty file"):
                raise TargetGone("host is not marked disposable")
            self.disposable = True

    def _exit_master(self) -> None:
        with contextlib.suppress(Exception):
            subprocess.run(self._ssh("-O", "exit", self.host), stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=_START_TIMEOUT_S, check=False)
        with contextlib.suppress(OSError):
            os.unlink(f"{self.control_dir}/m")

    def _ssh(self, *opts_and_args: str) -> list[str]:
        """The one argv builder: fixed options only, never -v, nothing free-form."""
        return [SSH, *(["-F", self._config] if self._config else []), "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "ControlMaster=auto",
                "-o", f"ControlPath={self.control_dir}/m",
                "-o", "ControlPersist=300",  # a master whose server died unannounced exits 5 min after last use
                "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes",
                "-o", "RequestTTY=no", "-o", "PermitLocalCommand=no", "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10", *opts_and_args]

    def _run(self, remote: str) -> subprocess.CompletedProcess:
        try:
            r = subprocess.run(self._ssh(self.host, "--", remote), stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, errors="replace", timeout=_START_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            raise TargetGone(f"ssh {self.host}: timed out after {_START_TIMEOUT_S} s") from None
        if r.returncode == 255:
            last = (r.stderr.strip().splitlines() or [""])[-1]
            raise TargetGone(f"ssh {self.host}: {last}")
        return r

    def _host_key(self) -> str:
        """The known host key ssh will check this host against: its fingerprint is the target's identity."""
        g = subprocess.run([SSH, *(["-F", self._config] if self._config else []), "-G", self.host],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=_START_TIMEOUT_S, check=False)
        if g.returncode != 0:
            raise TargetGone(f"ssh -G {self.host}: {g.stderr.strip()}")
        return _known_key(g.stdout)

    def _argv(self, argv: list[str], cwd: str, secs: int, env: dict[str, str]) -> list[str]:
        """Env values appear on the remote command line (visible in the host's process list): accepted.

        The command writes to files that `tail --pid` streams back and stops reading once the command has exited
        (after a last read to the end), so a job that escapes the call and keeps its output open cannot hold the
        channel (sshd closes it only at EOF): the call returns when the command does, as `docker exec` does."""
        envp = f"env -- {' '.join(f'{k}={shlex.quote(v)}' for k, v in env.items())} " if env else ""
        remote = (f"cd -- {shlex.quote(cwd)} 2>/dev/null || {{ echo 'gavel: chdir to cwd failed' >&2; exit 127; }}; "
                  "d=$(mktemp -d /tmp/.gavel-io.XXXXXXXX) || exit 125; : >\"$d/o\"; : >\"$d/e\"; exec 3<&0; "
                  f"{envp}timeout -k 5s {secs}s {shlex.join(argv)} <&3 3<&- >\"$d/o\" 2>\"$d/e\" & p=$!; exec 3<&-; "
                  "tail -s 0.05 -c +1 -f --pid=$p \"$d/o\" & a=$!; tail -s 0.05 -c +1 -f --pid=$p \"$d/e\" >&2; "
                  "wait $p; r=$?; wait $a; rm -rf -- \"$d\"; exit $r")
        # stdin through fd 3: a background job's own fd 0 is /dev/null in sh. Not exec'd (the trailing exit keeps
        # it so): timeout SIGKILLs its own group after -k, and the waiting shell turns that into 137, not ssh's 255
        return self._ssh(self.host, "--", remote)

    def _client_env(self, env: dict[str, str]) -> dict:
        return dict(os.environ)  # the call's env goes on the remote command line, never to the local client

    async def _alive(self) -> bool:
        proc = await asyncio.create_subprocess_exec(*self._ssh("-O", "check", self.host), stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        return await proc.wait() == 0

    def _gone(self) -> str:
        return f"ssh {self.host}: connection lost"

    def _cwd_failed(self, code: int, err: bytes) -> bool:
        return code == 127 and b"gavel: chdir to cwd failed" in err

    async def close(self) -> None:
        """Ends the master and removes a left-over socket; idempotent; never raises."""
        with contextlib.suppress(Exception):
            proc = await asyncio.create_subprocess_exec(*self._ssh("-O", "exit", self.host),
                                                        stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(proc.wait(), _START_TIMEOUT_S)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        with contextlib.suppress(OSError):
            os.unlink(f"{self.control_dir}/m")

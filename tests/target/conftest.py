import asyncio
import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

# One id per pytest session; labels this session's test containers.
SESSION = uuid.uuid4().hex
TEST_IMAGE = "ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
TEST_USER = "1000:1000"

import pytest

from gavel.target import procs
from gavel.target.local import LocalTarget
from gavel.target.sandbox import SECRET_PATHS, SandboxPaths, gavel_reads, render_profile, server_env
from gavel.target.tools import ToolOutput

SANDBOX = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")
sandbox_only = [pytest.mark.sandbox, pytest.mark.skipif(not SANDBOX, reason="macOS Seatbelt only")]


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def start_test_container(*, image: str = TEST_IMAGE, args: tuple[str, ...] = (),
                         cmd: tuple[str, ...] = ("sleep", "3600")) -> str:
    """A throwaway container under this session's label. By default unprivileged, with no host mount, network or
    socket; callers may add flags through `args` (the M3 C isolation tests do)."""
    return _docker("run", "-d", "--rm", "--init", "--label", f"gavel.test={SESSION}", "--cpus", "1",
                   "--memory", "2g", "--pids-limit", "256", "--tmpfs", "/small:size=1m", *args, image, *cmd)


def _session_containers() -> str:
    return _docker("ps", "-aq", "--filter", f"label=gavel.test={SESSION}")


_SLEEP_30 = re.compile(rb"^sleep 30[0-9]*$")
_PROCS = 'cd /proc && for p in [0-9]*; do cat "$p/cmdline" 2>/dev/null; echo; done'


def _stray_sleeps(cid: str) -> list[bytes]:
    out = subprocess.run(["docker", "exec", cid, "/bin/sh", "-c", _PROCS], check=False, capture_output=True).stdout
    lines = (line.rstrip(b"\0").replace(b"\0", b" ") for line in out.split(b"\n"))
    return [line for line in lines if _SLEEP_30.match(line)]


def _until(cond, tries: int = 20) -> bool:
    """A killed job may take a moment to be reaped: poll before calling it a leftover."""
    for _ in range(tries):
        if cond():
            return True
        time.sleep(0.25)
    return cond()


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # a group of another user now holds the id: not ours, and not gone either
        return True
    return True


@pytest.fixture(scope="session", autouse=True)
def no_process_left():
    """Done when (A1): every process group the suite started on the laptop (LocalTarget: start_new_session) is gone
    at the end, checked by its recorded pgid rather than the laptop's whole process list."""
    pgids: list[int] = []
    spawn = asyncio.create_subprocess_exec

    async def recording(*args, **kw):
        proc = await spawn(*args, **kw)
        if kw.get("start_new_session"):
            pgids.append(proc.pid)
        return proc

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio, "create_subprocess_exec", recording)
        yield
    assert _until(lambda: not any(_group_alive(g) for g in pgids)), \
        f"laptop process groups left: {[g for g in pgids if _group_alive(g)]}"


@pytest.fixture(scope="session")
def test_container():
    cid = start_test_container()
    try:
        _docker("exec", cid, "sh", "-c", f"mkdir -p /work && chown {TEST_USER} /work")
        yield cid
    finally:
        stray = {c: _stray_sleeps(c) for c in _session_containers().split()}
        stray = {c: s for c, s in stray.items() if s and not _until(lambda c=c: not _stray_sleeps(c))}
        left = _session_containers().split()
        if left:  # a --rm container may already be removing itself: tolerate that, then re-list
            subprocess.run(["docker", "rm", "-f", *left], check=False, capture_output=True)
            for _ in range(20):
                if not _session_containers():
                    break
                time.sleep(0.5)
        assert not _session_containers(), "test containers left behind"
        assert not stray, f"sleep 30* left in this session's containers: {stray}"


def _docker_target(cid: str, user: str | None):
    from gavel.target.docker import DockerTarget
    home = f"/work/{uuid.uuid4().hex}"  # a fresh home per test in the shared container
    _docker("exec", *(["-u", user] if user else []), cid, "mkdir", home)
    return DockerTarget(cid, home, user=user)


@pytest.fixture(params=["local", pytest.param("docker", marks=pytest.mark.docker)])
def target(request, tmp_path):
    return make_target(request, tmp_path)


def make_target(request, tmp_path):
    if request.param == "ssh":
        return request.getfixturevalue("ssh_target")
    if request.param == "docker":
        return _docker_target(request.getfixturevalue("test_container"), None)
    home, scratch = tmp_path / "home", tmp_path / "scratch"
    home.mkdir()
    scratch.mkdir()
    return LocalTarget(str(home), scratch=str(scratch), unsandboxed_for_tests=True)


@pytest.fixture
def docker_target_user(test_container):
    return _docker_target(test_container, TEST_USER)


def sandboxed(paths: SandboxPaths, argv: list[str], cwd: str) -> subprocess.CompletedProcess:
    """Run argv under /usr/bin/sandbox-exec with the rendered profile and the server's four variables."""
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", render_profile(paths), *argv], check=False,
                          cwd=cwd,
                          env=server_env(paths.scratch, paths.home), capture_output=True, text=True, timeout=60)


@pytest.fixture
def fake_home(tmp_path):
    """A home in tmp_path with a canary under every secret path: secret tests never touch the real home."""
    home = tmp_path / "home"
    for rel in (*SECRET_PATHS, "Documents"):
        (home / rel).mkdir(parents=True)
        (home / rel / "x").write_text(f"canary {rel}\n")
    (home / ".zsh_history").write_text("canary history\n")
    (home / ".gitconfig").write_text("[core]\n\tpager = cat\n")
    (home / ".config" / "git").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "git" / "ignore").write_text("*.swp\n")
    return Path(os.path.realpath(home))


# --- the sandboxed laptop server (M3 A2 Task 4, ruling 8) -------------------------------------------------------

_LAUNCHED: list[tuple[int, int]] = []  # (pid, start time) of every laptop server this session launched
_REAL_COURT = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".court")  # the real home's, whatever HOME says
_SLEEP_309 = re.compile(r"sleep 309[0-9]")
_TESTS = os.path.dirname(os.path.realpath(__file__))


def _ps() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, command line), read-only, outside the sandbox."""
    out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True,
                         check=False).stdout
    rows = {}
    for line in out.splitlines():
        f = line.split(None, 2)
        if len(f) >= 2 and f[0].isdigit() and f[1].isdigit():
            rows[int(f[0])] = (int(f[1]), f[2] if len(f) == 3 else "")
    return rows


def stray_sleeps() -> list[tuple[int, int]]:
    """(pid, start) of every process whose command line is exactly `sleep 309N` and that this session's servers
    started: its parent chain reaches a launched server, or ends in a process reparented to 1 that started after
    the first server did (a job whose shell exited)."""
    launched = [(p, t) for p, t in _LAUNCHED if t is not None]
    if not launched:
        return []
    rows, servers, first = _ps(), {p for p, _ in launched}, min(t for _, t in launched)
    found = []
    for pid, (_, cmd) in rows.items():
        if not _SLEEP_309.fullmatch(cmd) or (start := procs.start_time(pid)) is None:
            continue
        p, seen = pid, set()
        while p in rows and rows[p][0] > 1 and rows[p][0] not in servers and p not in seen:
            seen.add(p)
            p = rows[p][0]
        top = rows.get(p, (0, ""))[0]
        if top in servers or (top == 1 and (procs.start_time(p) or 0) >= first):
            found.append((pid, start))
    return found


def _stop_recorded(pids: list[tuple[int, int]]) -> list[int]:
    """TERM, then KILL after 2 s, only the given (pid, start) that are still that same process."""
    live = [(p, t) for p, t in pids if t is not None and procs.start_time(p) == t]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p, t in live:
            if procs.start_time(p) == t:
                try:
                    os.kill(p, sig)
                except ProcessLookupError:
                    pass
        if sig == signal.SIGTERM:
            _until(lambda: all(procs.start_time(p) != t for p, t in live), 8)
    return [p for p, _ in live]


def _court_state() -> tuple[bool, list[str] | None]:
    """Whether the real ~/.court exists, and its entries with their sizes and times: Court keeps its real run logs
    there (M3 C), so the folder may exist; a test may never create or change it."""
    if not os.path.lexists(_REAL_COURT):
        return False, None
    return True, sorted(f"{p}:{p.lstat().st_size}:{p.lstat().st_mtime_ns}" for p in Path(_REAL_COURT).rglob("*"))


@pytest.fixture(scope="session", autouse=True)
def laptop_safety():
    """R3 and P3: at the end, ~/.court as it was at the start (never removed or written here), no laptop server and
    no `sleep 309N` of this session left; only recorded pids, or exact `sleep 309N` in a launched server's tree, are
    signalled."""
    before = _court_state()
    yield
    try:
        servers = _stop_recorded(_LAUNCHED)
        sleeps = []
        if not _until(lambda: not stray_sleeps(), 8):
            sleeps = _stop_recorded(stray_sleeps())
        assert not servers, f"laptop servers left running (killed by recorded pid): {servers}"
        assert not sleeps, f"sleep 309N left by laptop servers (killed by exact pid): {sleeps}"
    finally:
        assert _court_state() == before, f"{_REAL_COURT} changed during the tests: left in place, find what did it"


def _facts(text: str) -> dict:
    try:
        return json.loads(text.rsplit("\n", 1)[-1])["facts"]
    except (ValueError, KeyError, TypeError):
        return {}


def _tool(name: str, params: tuple[str, ...]):
    async def call(self, *args, **kw):
        return await self.call(name, {**dict(zip(params, args)), **kw})
    call.__name__ = name
    return call


class StdioSession:
    """ToolSession's seven methods over a real sandboxed server's stdio (JSON-RPC lines). `target` is a host-side,
    unsandboxed LocalTarget on ROOT for test set-up; its `pids` are the survivors the server reported (_alive)."""

    def __init__(self, proc, target, paths: SandboxPaths, err: Path):
        self.proc, self.target, self.paths, self.err, self._id = proc, target, paths, err, 0
        self.home = target.home

    async def _send(self, msg: dict) -> None:
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def _answer(self, n: int, timeout: float) -> dict:
        while True:
            line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
            if not line:
                raise RuntimeError(f"laptop server exited: {self.err.read_text()[-2000:]}")
            msg = json.loads(line)
            if msg.get("id") == n or (msg.get("id") is None and "error" in msg):  # a request it could not parse
                return msg

    async def start(self) -> "StdioSession":
        await self._send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
        await self._answer(0, 30)
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    async def call(self, name: str, args: dict) -> ToolOutput:
        self._id += 1
        await self._send({"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                          "params": {"name": name, "arguments": args}})
        timeout = args.get("timeout_s", 120)
        m = await self._answer(self._id, 60 + (timeout if isinstance(timeout, (int, float)) else 0))
        if "result" not in m:
            return ToolOutput(json.dumps(m.get("error")), True, {})
        text = "".join(c.get("text", "") for c in m["result"]["content"])
        out = ToolOutput(text, bool(m["result"].get("isError")), _facts(text))
        self.target.pids += [p for p in out.facts.get("survivors", []) if isinstance(p, int)]
        return out

    read_file = _tool("read_file", ("path", "offset", "limit"))
    write_file = _tool("write_file", ("path", "content"))
    edit_file = _tool("edit_file", ("path", "old_text", "new_text"))
    shell = _tool("shell", ("command", "timeout_s"))
    list_dir = _tool("list_dir", ("path",))
    stat = _tool("stat", ("path",))
    disk_free = _tool("disk_free", ("path",))

    async def close(self, timeout: float = 10) -> None:
        """Closes stdin and waits for the server to exit; safe twice."""
        if self.proc.returncode is None:
            if not self.proc.stdin.is_closing():
                self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout)
            except TimeoutError:
                await asyncio.to_thread(_stop_recorded, [p for p in _LAUNCHED if p[0] == self.proc.pid])
                await self.proc.wait()


def laptop_paths(tmp_path, fake_home, *, reads: tuple[str, ...] = ()) -> SandboxPaths:
    t = Path(os.path.realpath(tmp_path))
    root, scratch, snap = t / "root", t / "run" / "scratch", t / "run" / "snap"
    for d in (root, scratch, snap):
        d.mkdir(parents=True, exist_ok=True)
    (snap / "keep").write_text("snap\n")
    return SandboxPaths(str(root), str(scratch), str(snap), str(fake_home), (), (*gavel_reads(), *reads))


def laptop_argv(paths: SandboxPaths, *, nocheck: bool = False, profile: str | None = None) -> list[str]:
    server = [f"{_TESTS}/nocheck_server.py"] if nocheck else ["-m", "gavel.target"]
    return ["/usr/bin/sandbox-exec", "-p", profile or render_profile(paths), sys.executable, *server,
            "--kind", "local", "--root", paths.root, "--scratch", paths.scratch, "--snap", paths.snap,
            "--host", "mac:test"]


def server_pid(root: str) -> int:
    """The laptop server's pid, found by its own ROOT in its command line; polled, since `ps` may catch it while
    sandbox-exec (whose long profile argument it may truncate) has not yet exec'd Python."""
    for _ in range(100):
        found = [p for p, (_, cmd) in _ps().items() if f"--root {root} " in cmd and "-m gavel.target" in cmd]
        if len(found) == 1:
            return found[0]
        time.sleep(0.05)
    raise AssertionError(f"no single laptop server for {root}")


def record(pid: int) -> None:
    _LAUNCHED.append((pid, procs.start_time(pid)))


async def laptop_server(tmp_path, fake_home, *, nocheck: bool = False) -> StdioSession:
    """A real `python -m gavel.target --kind local` under sandbox-exec, with the server's four variables."""
    paths = laptop_paths(tmp_path, fake_home, reads=(_TESTS,) if nocheck else ())
    err = Path(os.path.realpath(tmp_path)) / "server.err"
    with open(err, "wb") as f:  # noqa: ASYNC230 - a local file opened once, before the server starts
        proc = await asyncio.create_subprocess_exec(
            *laptop_argv(paths, nocheck=nocheck), cwd=paths.root, env=server_env(paths.scratch, paths.home),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=f, limit=64 * 1024 * 1024)
    record(proc.pid)
    host_scratch = Path(os.path.realpath(tmp_path)) / "host-scratch"
    host_scratch.mkdir(exist_ok=True)
    host = LocalTarget(paths.root, scratch=str(host_scratch), unsandboxed_for_tests=True)
    host.pids = []
    return await StdioSession(proc, host, paths, err).start()


# --- the ssh target's throwaway sshd (M3 B Task 1) -----------------------------------------------------------------

SSHD_IMAGE = "gavel-test-sshd:24.04"
SSH = "/usr/bin/ssh"
_SSH_RUNS: list[tuple[str, str]] = []  # (control folder, ssh config) of every SshTarget the session tried
_SSH_MASTERS: list[tuple[int, int | None]] = []  # (pid, start time) of every master the session saw
_BAD_ARGV: list[list[str]] = []


def _check_argv(args) -> None:
    """Every ssh carries -F <tmp config> and every ssh-keygen -f <tmp file> (inside the user temp folder): the
    owner's own setup never runs."""
    if not isinstance(args, (list, tuple)) or not args:
        return
    argv, name = [str(a) for a in args], os.path.basename(str(args[0]))
    flag = {"ssh": "-F", "ssh-keygen": "-f"}.get(name)
    value = argv[argv.index(flag) + 1] if flag is not None and flag in argv[:-1] else ""
    # ssh-keygen also reads the config's GlobalKnownHostsFile /dev/null; ssh -F /dev/null would use the owner's keys
    if flag is not None and not (_in_tmp(value) or (name == "ssh-keygen" and value == "/dev/null")):
        _BAD_ARGV.append(argv)
        raise AssertionError(f"refused, would use the owner's own ssh setup: {argv}")


_TMP = os.path.realpath(tempfile.gettempdir())  # pytest's tmp_path and mkdtemp both live here


def _in_tmp(path: str) -> bool:
    """The -F config or -f key file is the test's own: a file inside the user temp folder."""
    return bool(path) and os.path.realpath(path).startswith(_TMP + os.sep)


def _master_pid(control: str, config: str) -> int | None:
    r = subprocess.run([SSH, "-F", config, "-o", f"ControlPath={control}/m", "-O", "check", "gavel-test"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
    m = re.search(r"pid=(\d+)", r.stderr)
    return int(m.group(1)) if r.returncode == 0 and m else None


def record_master(control: str, config: str) -> None:
    if (pid := _master_pid(control, config)) is not None:
        _SSH_MASTERS.append((pid, procs.start_time(pid)))


@pytest.fixture(scope="session", autouse=True)
def ssh_safety():
    """Every ssh/ssh-keygen the session starts is checked before it runs; at the end every control folder the
    session made gets `ssh -O exit` and is removed, and no master the session saw is left (by recorded pid)."""
    real = subprocess.Popen

    class Guarded(real):
        def __init__(self, args, *a, **kw):
            _check_argv(args)
            super().__init__(args, *a, **kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "Popen", Guarded)
        yield
        for control, config in _SSH_RUNS:
            if os.path.isdir(control):
                record_master(control, config)
                subprocess.run([SSH, "-F", config, "-o", f"ControlPath={control}/m", "-O", "exit", "gavel-test"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
                shutil.rmtree(control)
    left = [p for p, t in _SSH_MASTERS if t is not None and not _until(lambda p=p, t=t: procs.start_time(p) != t)]
    assert not left, f"ssh masters left running: {left}"
    assert not _BAD_ARGV, f"ssh or ssh-keygen without -F/-f: {_BAD_ARGV}"


@dataclass(frozen=True)
class SshHost:
    port: int
    config: Path
    key: Path
    known_hosts: Path
    container_id: str


def _wait_banner(port: int, secs: float = 10) -> None:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
                if s.recv(64).startswith(b"SSH-2.0"):
                    return
        except OSError:
            pass
        time.sleep(0.2)
    raise AssertionError(f"no SSH-2.0 banner on 127.0.0.1:{port}")


def write_ssh_config(path: Path, port: int, key: Path, known_hosts: Path) -> Path:
    path.write_text(f"Host gavel-test\n  HostName 127.0.0.1\n  Port {port}\n  User gavel\n  IdentityFile {key}\n"
                    f"  IdentitiesOnly yes\n  IdentityAgent none\n  UserKnownHostsFile {known_hosts}\n"
                    f"  GlobalKnownHostsFile /dev/null\n")
    return path


def start_sshd(tmp: Path, key: Path) -> SshHost:
    """A throwaway sshd container on 127.0.0.1 only, with `key` authorised for user gavel; its host key in
    <tmp>/known_hosts and a config in <tmp>/ssh_config. The caller removes it by id."""
    if subprocess.run(["docker", "image", "inspect", SSHD_IMAGE], capture_output=True, check=False).returncode:
        pytest.skip("gavel-test-sshd image missing (built once by the controller; see the plan)")
    cid = start_test_container(image=SSHD_IMAGE, args=("-p", "127.0.0.1::22"), cmd=())
    try:
        port = int(_docker("port", cid, "22/tcp").splitlines()[0].rsplit(":", 1)[1])
        _wait_banner(port)
        # pam_umask's user-private-group rule gives gavel 002; the shared tests expect the usual 022
        _docker("exec", "-u", "root", cid, "sed", "-i", "s/^USERGROUPS_ENAB yes/USERGROUPS_ENAB no/", "/etc/login.defs")
        subprocess.run(["docker", "exec", "-i", "-u", "gavel", cid, "sh", "-c",
                        "umask 077; mkdir -p ~/.ssh; cat > ~/.ssh/authorized_keys"],
                       input=Path(f"{key}.pub").read_bytes(), check=True, capture_output=True)
        host_pub = _docker("exec", cid, "cat", "/etc/ssh/ssh_host_ed25519_key.pub")  # trusted: the test made it
        (tmp / "host_key.pub").write_text(host_pub + "\n")
        known = tmp / "known_hosts"
        known.write_text(f"[127.0.0.1]:{port} {host_pub}\n")
        return SshHost(port, write_ssh_config(tmp / "ssh_config", port, key, known), key, known, cid)
    except BaseException:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)
        raise


@pytest.fixture(scope="session")
def sshd_host(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sshd")
    for name in ("key", "other_key"):
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "gavel-test",
                        "-f", str(tmp / name)], check=True, capture_output=True)
    host = start_sshd(tmp, tmp / "key")
    try:
        yield host
    finally:
        subprocess.run(["docker", "rm", "-f", host.container_id], capture_output=True, check=False)


def control_dir(config: Path) -> str:
    """A 0700 control folder in the user temp folder (short enough for the 104-byte socket limit), recorded."""
    d = tempfile.mkdtemp(prefix="gt-")
    _SSH_RUNS.append((d, str(config)))
    return d


def open_ssh(host: SshHost, home: str | None, *, config: Path | None = None, **kw):
    from gavel.target.ssh import SshTarget
    cfg = config or host.config
    d = control_dir(cfg)
    try:
        t = SshTarget("gavel-test", home, control_dir=d, ssh_config=str(cfg), **kw)
    finally:
        record_master(d, str(cfg))
    return t


def refused_ssh(host: SshHost, home: str | None, match: str, **kw) -> None:
    """Constructing fails with TargetGone(match), and no master is left behind on that control folder."""
    from gavel.target.base import TargetGone
    from gavel.target.ssh import SshTarget
    d = control_dir(host.config)
    with pytest.raises(TargetGone, match=match):
        SshTarget("gavel-test", home, control_dir=d, ssh_config=str(host.config), **kw)
    assert _master_pid(d, str(host.config)) is None, "a refused start-up left its master running"
    assert _until(lambda: not [p for p, (_, cmd) in _ps().items() if f"ControlPath={d}/m" in cmd]), \
        "an ssh of the refused start-up is still running"
    assert not os.path.lexists(f"{d}/m")


async def close_ssh(t) -> None:
    await t.close()
    shutil.rmtree(t.control_dir, ignore_errors=True)


def new_ssh_target(host: SshHost):
    """A disposable SshTarget with a fresh home on the session's sshd; the caller ends it with close_ssh."""
    home = f"/home/gavel/w/{uuid.uuid4().hex}"
    _docker("exec", "-u", "gavel", host.container_id, "mkdir", "-p", home)
    return open_ssh(host, home, disposable=True)


@pytest.fixture
async def ssh_target(sshd_host):
    t = new_ssh_target(sshd_host)
    try:
        yield t
    finally:
        await close_ssh(t)

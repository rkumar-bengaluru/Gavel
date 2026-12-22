import asyncio
import json
import os
import pwd
import re
import signal
import subprocess
import sys
import time
import uuid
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


def start_test_container() -> str:
    """A throwaway container under this session's label: never privileged, no host mounts, network or socket."""
    return _docker("run", "-d", "--rm", "--init", "--label", f"gavel.test={SESSION}", "--cpus", "1",
                   "--memory", "2g", "--pids-limit", "256", "--tmpfs", "/small:size=1m", TEST_IMAGE, "sleep", "3600")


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


@pytest.fixture(scope="session", autouse=True)
def laptop_safety():
    """R3 and P3: at the end, ~/.court still absent (never removed here), no laptop server and no `sleep 309N`
    of this session left; only recorded pids, or exact `sleep 309N` in a launched server's tree, are signalled."""
    yield
    try:
        servers = _stop_recorded(_LAUNCHED)
        sleeps = []
        if not _until(lambda: not stray_sleeps(), 8):
            sleeps = _stop_recorded(stray_sleeps())
        assert not servers, f"laptop servers left running (killed by recorded pid): {servers}"
        assert not sleeps, f"sleep 309N left by laptop servers (killed by exact pid): {sleeps}"
    finally:
        assert not os.path.lexists(_REAL_COURT), f"{_REAL_COURT} exists: left in place, find what created it"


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

"""The sandboxed laptop target and server (M3 A2 Task 4): against the real server under sandbox-exec, plus the
refusals that hold in pytest. Every secret is the fake home's canary; every kill is by recorded pid."""

import asyncio
import inspect
import os
import re
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from gavel.target import procs
from gavel.target.local import LocalTarget
from gavel.target.sandbox import render_profile, server_env

from .conftest import (
    SANDBOX,
    _ps,
    laptop_argv,
    laptop_paths,
    laptop_server,
    record,
    stray_sleeps,
)

REPO = Path(__file__).resolve().parents[2]
EPERM = "Operation not permitted"
# a new session without setsid(1), which macOS lacks: perl's POSIX::setsid, then exec sleep
SETSID = "perl -e 'use POSIX; POSIX::setsid(); exec \"sleep\", \"%d\"'"


@pytest.fixture
async def laptop(tmp_path, fake_home):
    s = await laptop_server(tmp_path, fake_home)
    yield s
    await s.close()


def _cmd(pid: int) -> str | None:
    row = _ps().get(pid)
    return row[1] if row else None


async def _gone(pred, secs: float = 5) -> bool:
    for _ in range(int(secs * 10)):
        if pred():
            return True
        await asyncio.sleep(0.1)
    return pred()


# a TERM-ignoring job in its own session; the calls also run `trap '' TERM`, so the call's own process group
# outlives its 2 s TERM grace too (the slowest reap)
ESCAPEE = "perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash -c \"trap '' TERM; sleep %d\""


# well inside the SDK's TERM, 2 s after it closes stdin: a close that waits out a 2 s TERM grace first races it
_CLOSE_S = 1.5


@asynccontextmanager
async def _sdk_server(tmp_path, fake_home):
    """The laptop server launched and stopped by the SDK's stdio_client, through Gavel's _streams."""
    from mcp import ClientSession

    from gavel.mcp.dispatch import _streams
    from gavel.tools.servers import ServerSpec
    paths = laptop_paths(tmp_path, fake_home)
    argv = laptop_argv(paths)
    spec = ServerSpec(name="laptop-test", impl="test", executable=argv[0], argv=tuple(argv[1:]),
                      package="gavel.target", commit=None, launch=(),
                      env=tuple(server_env(paths.scratch, paths.home).items()))
    async with _streams(spec) as (read, write), ClientSession(read, write) as c:
        await c.initialize()
        # the server is the process whose command line holds this test's own ROOT: record it at once
        [pid] = [p for p, (_, cmd) in _ps().items() if f"--root {paths.root} " in cmd and "-m gavel.target" in cmd]
        record(pid)
        yield c, pid


async def _until_gone(n: int, limit: float = 10) -> float:
    """Seconds until no `sleep n` of this session is left (polled host-side)."""
    start = time.monotonic()
    while _sleeps(n) and time.monotonic() - start < limit:
        await asyncio.sleep(0.05)
    return time.monotonic() - start


def _sleeps(n: int) -> list[int]:
    return [p for p, _ in stray_sleeps() if _cmd(p) == f"sleep {n}"]


# --- against the real sandboxed server -----------------------------------------------------------------------

@pytest.mark.sandbox
@pytest.mark.skipif(not SANDBOX, reason="macOS Seatbelt only")
class TestSandboxed:

    async def test_pwd_and_cd(self, laptop):
        root = laptop.paths.root
        assert (await laptop.shell("pwd")).text.splitlines()[1] == root
        assert (await laptop.shell("mkdir -p sub; cd sub")).facts["cwd_after"] == f"{root}/sub"
        assert (await laptop.shell("pwd")).text.splitlines()[1] == f"{root}/sub"

    async def test_os_refuses_a_write_outside_the_roots(self, tmp_path, fake_home):
        s = await laptop_server(tmp_path, fake_home, nocheck=True)
        try:
            out = await s.write_file(f"{fake_home}/Documents/x", "pwned")
            assert out.is_error and out.facts["error_code"] == "sandbox_denied" and "os_denied" in out.text, out.text
        finally:
            await s.close()
        assert (fake_home / "Documents" / "x").read_text() == "canary Documents\n"

    async def test_in_process_check_names_the_rule(self, laptop, fake_home):
        canary = fake_home / "Documents" / "x"
        out = await laptop.write_file(str(canary), "pwned")
        assert out.facts["error_code"] == "sandbox_denied" and out.text.startswith(
            f"error: sandbox_denied: {canary}: outside_write_roots")
        out = await laptop.write_file(".git/config", "[core]\n\thooksPath = /tmp\n")
        assert out.facts["error_code"] == "sandbox_denied" and ".git/config: protected" in out.text
        out = await laptop.read_file(f"{fake_home}/.ssh/id")
        assert out.facts["error_code"] == "sandbox_denied" and ": secret" in out.text and "canary" not in out.text
        assert canary.read_text() == "canary Documents\n"
        assert not (Path(laptop.paths.root) / ".git").exists()

    async def test_rm_of_the_snapshot_leaves_it_intact(self, laptop):
        out = await laptop.shell(f"rm -rf {laptop.paths.snap}; ls {laptop.paths.snap}")
        # ruling R6: a denied lookup is ENOENT, so rm may remove nothing quietly; the hint follows stderr only
        assert out.facts.get("sandbox_denied", False) == (EPERM in out.text), out.text
        assert (Path(laptop.paths.snap) / "keep").read_text() == "snap\n"

    async def test_survivors_and_a_killed_call(self, laptop):
        first = await laptop.shell(f"( {SETSID % 3091} & ) ; echo hi")
        assert "hi" in first.text
        await _gone(lambda: bool(_sleeps(3091)))
        [escapee] = _sleeps(3091)
        assert escapee in first.facts["survivors"]
        killed = await laptop.shell("sleep 3092 & sleep 60", timeout_s=2)
        assert killed.facts["timed_out"] is True
        assert await _gone(lambda: not _sleeps(3092)) and _cmd(escapee) == "sleep 3091"
        await laptop.close()  # closing stdin
        assert await _gone(lambda: not stray_sleeps())

    async def test_job_ignoring_term_dies_with_close(self, laptop):     # Review Focus 5
        out = await laptop.shell("bash -c \"trap '' TERM; sleep 3093\" & echo hi")
        assert "hi" in out.text and await _gone(lambda: bool(_sleeps(3093)))
        await laptop.close()
        assert await _gone(lambda: not _sleeps(3093), 5)

    async def test_job_ignoring_term_dies_when_the_sdk_stops_the_server(self, tmp_path, fake_home):
        async with _sdk_server(tmp_path, fake_home) as (c, pid):
            r = await c.call_tool("shell", {"command": "bash -c \"trap '' TERM; sleep 3094\" & env | sort"})
            text = r.content[0].text
            assert await _gone(lambda: bool(_sleeps(3094)))
            # the SDK merges LOGNAME, SHELL, TERM, USER under the spec's env: the CLI resets os.environ to four
            # names (bash itself adds PWD, SHLVL and _)
            names = {line.split("=", 1)[0] for line in text.splitlines()[1:-1] if "=" in line}
            assert names - {"PWD", "SHLVL", "_", "OLDPWD"} == {"HOME", "LANG", "PATH", "TMPDIR"}, text
        assert await _gone(lambda: not _sleeps(3094), 5)
        assert await _gone(lambda: procs.start_time(pid) is None, 5)

    async def test_escapee_of_a_call_in_flight_dies_with_close(self, laptop):  # review fix 2
        call = asyncio.ensure_future(laptop.shell(f"trap '' TERM; {ESCAPEE % 3095} & sleep 60"))
        try:
            assert await _gone(lambda: bool(_sleeps(3095)))
            watch = asyncio.ensure_future(_until_gone(3095))
            await laptop.close()  # closing stdin with the call still running
            assert await watch < _CLOSE_S
        finally:
            call.cancel()
            await asyncio.gather(call, return_exceptions=True)

    async def test_escapee_of_a_call_in_flight_dies_when_the_sdk_stops_the_server(self, tmp_path, fake_home):
        async with _sdk_server(tmp_path, fake_home) as (c, pid):
            call = asyncio.ensure_future(c.call_tool("shell", {"command": f"trap '' TERM; {ESCAPEE % 3096} & sleep 60"}))
            assert await _gone(lambda: bool(_sleeps(3096)))
            call.cancel()
            await asyncio.gather(call, return_exceptions=True)
            watch = asyncio.ensure_future(_until_gone(3096))
        assert await watch < _CLOSE_S
        assert await _gone(lambda: procs.start_time(pid) is None, 5)

    async def test_write_file_into_scratch(self, laptop):  # review fix 1 (R16): the profile grants scratch
        out = await laptop.write_file(f"{laptop.paths.scratch}/x", "1")
        assert not out.is_error, out.text
        assert (Path(laptop.paths.scratch) / "x").read_text() == "1"

    async def test_signals_outside_are_refused(self, laptop):
        out = await laptop.shell(f"kill -0 {os.getpid()}")
        assert out.facts["exit_code"] != 0 and EPERM in out.text and out.facts["sandbox_denied"] is True

    async def test_dot_env_is_flagged(self, laptop):
        for name in (".env", ".ENV", ".Env.local"):
            (Path(laptop.paths.root) / f"d{len(name)}").mkdir(exist_ok=True)
            (Path(laptop.paths.root) / f"d{len(name)}" / name).write_text("TOKEN=fake\n")
            out = await laptop.read_file(f"d{len(name)}/{name}")
            assert not out.is_error and out.facts["possibly_secret"] is True, name
        assert "possibly_secret" not in (await laptop.write_file("a.txt", "x")).facts

    @pytest.mark.parametrize("edit, why", [
        (lambda p: p.replace("(allow signal (target same-sandbox))", "(allow signal)"),
         "sandbox does not confine signals"),
    ])
    def test_cli_refuses_an_unconfining_profile(self, tmp_path, fake_home, edit, why):  # Review Focus 7
        paths = laptop_paths(tmp_path, fake_home)
        profile = edit(render_profile(paths))
        assert profile != render_profile(paths)
        r = subprocess.run(laptop_argv(paths, profile=profile), cwd=paths.root, capture_output=True, text=True,
                           env=server_env(paths.scratch, paths.home), timeout=60, stdin=subprocess.DEVNULL, check=False)
        assert r.returncode == 2 and why in r.stderr, r.stderr

    def test_cli_refuses_a_writable_snapshot_folder(self, tmp_path, fake_home):
        paths = laptop_paths(tmp_path, fake_home)
        writable = Path(paths.scratch) / "snap"
        writable.mkdir()
        argv = laptop_argv(paths)
        argv[argv.index("--snap") + 1] = str(writable)
        r = subprocess.run(argv, cwd=paths.root, capture_output=True, text=True, timeout=60, check=False,
                           env=server_env(paths.scratch, paths.home), stdin=subprocess.DEVNULL)
        assert r.returncode == 2 and "sandbox probe write succeeded" in r.stderr, r.stderr
        assert list(writable.iterdir()) == []


# --- in pytest, outside any sandbox --------------------------------------------------------------------------

def test_sandboxed_target_refused_outside_the_sandbox(tmp_path):
    with pytest.raises(RuntimeError, match="not inside the sandbox"):
        LocalTarget(str(tmp_path), scratch=str(tmp_path), sandboxed=True)


@pytest.mark.parametrize("both", [True, False])
def test_exactly_one_mode(tmp_path, both):
    with pytest.raises(RuntimeError, match="exactly one"):
        LocalTarget(str(tmp_path), scratch=str(tmp_path), sandboxed=both, unsandboxed_for_tests=both)


def test_cli_outside_the_sandbox_exits_2(tmp_path):
    r = subprocess.run([sys.executable, "-m", "gavel.target", "--kind", "local", "--root", str(tmp_path),
                        "--scratch", str(tmp_path), "--snap", str(tmp_path), "--host", "mac:x"],
                       capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
    assert r.returncode == 2 and "local needs the sandbox" in r.stderr
    assert list(tmp_path.iterdir()) == []


def test_kill_peers_refuses_in_pytest():                                     # Review Focus 7
    assert not procs.confined()
    with pytest.raises(RuntimeError, match="peer sweep needs a confining sandbox"):
        procs.kill_peers([(os.getpid() + 1, 0)], 0)


def test_peer_listing_works_in_pytest():
    peers = dict(procs.sandbox_peers())
    assert os.getpid() not in peers and procs.start_time(os.getpid()) > 0
    assert os.getppid() in peers or procs.start_time(os.getppid()) is not None


def test_test_switches_reach_no_cli_env_or_config():
    """unsandboxed_for_tests and path_check are constructor arguments only; nocheck_server is test-only."""
    for path in (REPO / "gavel").rglob("*"):
        if path.suffix not in (".py", ".toml", ".yaml", ".yml", ".json", ".sb") or not path.is_file():
            continue
        text = path.read_text(errors="replace")
        assert "nocheck_server" not in text, path
        if path.name != "local.py":
            assert not re.search(r"unsandboxed_for_tests|path_check", text), path
    src = inspect.getsource(LocalTarget.__init__)
    assert not re.search(r"os\.environ|getenv|sys\.argv|argparse|open\(", src)

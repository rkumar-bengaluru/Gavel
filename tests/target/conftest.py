import asyncio
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

# One id per pytest session; labels this session's test containers.
SESSION = uuid.uuid4().hex
TEST_IMAGE = "ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
TEST_USER = "1000:1000"

import pytest

from gavel.target.local import LocalTarget
from gavel.target.sandbox import SECRET_PATHS, SandboxPaths, render_profile, server_env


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

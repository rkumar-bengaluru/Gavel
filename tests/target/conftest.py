import subprocess
import time
import uuid

# One id per pytest session; labels this session's test containers.
SESSION = uuid.uuid4().hex
TEST_IMAGE = "ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
TEST_USER = "1000:1000"

import pytest

from gavel.target.local import LocalTarget


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def start_test_container() -> str:
    """A throwaway container under this session's label: never privileged, no host mounts, network or socket."""
    return _docker("run", "-d", "--rm", "--init", "--label", f"gavel.test={SESSION}", "--cpus", "1",
                   "--memory", "2g", "--pids-limit", "256", "--tmpfs", "/small:size=1m", TEST_IMAGE, "sleep", "3600")


def _session_containers() -> str:
    return _docker("ps", "-aq", "--filter", f"label=gavel.test={SESSION}")


@pytest.fixture(scope="session")
def test_container():
    cid = start_test_container()
    try:
        _docker("exec", cid, "sh", "-c", f"mkdir -p /work && chown {TEST_USER} /work")
        yield cid
    finally:
        left = _session_containers().split()
        if left:  # a --rm container may already be removing itself: tolerate that, then re-list
            subprocess.run(["docker", "rm", "-f", *left], check=False, capture_output=True)
            for _ in range(20):
                if not _session_containers():
                    break
                time.sleep(0.5)
        assert not _session_containers(), "test containers left behind"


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

"""M3 C: docker_isolation, one `docker inspect` judged. Every container is this session's gavel.test one, removed by
id; no host path is ever mounted (the bind-mount rule is checked on a faked inspect)."""

import subprocess
import uuid

import pytest

from gavel.target.docker import DockerTarget, docker_isolation, isolation_of

from .conftest import SESSION, _docker, start_test_container

PLAIN = {"HostConfig": {"Privileged": False, "NetworkMode": "bridge", "PidMode": ""}, "Mounts": []}


def _rm(cid: str) -> None:
    subprocess.run(["docker", "rm", "-f", cid], check=False, capture_output=True)


@pytest.mark.docker
@pytest.mark.parametrize("args,want", [
    ((), "ok"),
    (("--privileged",), "no:privileged"),  # the one privileged container: no mounts, removed by id below
    (("--network", "host"), "no:host_network"),
    (("--pid", "host"), "no:host_pid"),
])
def test_docker_isolation(args, want):
    cid = start_test_container(args=args)
    try:
        assert docker_isolation(cid) == want
        assert DockerTarget(cid, "/tmp").identity["isolation"] == want
    finally:
        _rm(cid)


@pytest.mark.docker
def test_docker_socket_named_volume():
    """A named volume at the socket path inside the container: no host path, and still refused."""
    vol = f"gavel-test-sock-{uuid.uuid4().hex[:12]}"
    _docker("volume", "create", "--label", f"gavel.test={SESSION}", vol)
    cid = ""
    try:
        cid = start_test_container(args=("--mount", f"type=volume,source={vol},target=/var/run/docker.sock"))
        assert docker_isolation(cid) == "no:docker_socket"
    finally:
        if cid:
            _rm(cid)
        subprocess.run(["docker", "volume", "rm", vol], check=False, capture_output=True)


@pytest.mark.docker
def test_docker_isolation_gone_container_fails_closed():
    assert docker_isolation(f"gavel-none-{uuid.uuid4().hex}") == "no:inspect"


def test_isolation_of_parser():
    assert isolation_of(PLAIN) == "ok"
    bind = {**PLAIN, "Mounts": [{"Type": "bind", "Source": "/x", "Destination": "/y"}]}
    assert isolation_of(bind) == "no:bind_mount"
    sock = {**PLAIN, "Mounts": [{"Type": "volume", "Source": "/v/_data", "Destination": "/run/docker.sock"}]}
    assert isolation_of(sock) == "no:docker_socket"
    for bad in (None, {}, [], {"HostConfig": {}, "Mounts": []}, {**PLAIN, "Mounts": None},
                {**PLAIN, "HostConfig": {**PLAIN["HostConfig"], "Privileged": None}}):
        assert isolation_of(bad) != "ok", bad

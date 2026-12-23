"""M3 C: docker_isolation, one `docker inspect` judged. Every container is this session's gavel.test one, removed by
id; no host path is ever mounted (the bind-mount rule is checked on a faked inspect)."""

import subprocess
import uuid

import pytest

from gavel.target.docker import DockerTarget, docker_isolation, isolation_of

from .conftest import SESSION, _docker, start_test_container

CID = "ab12cd34ef56"
PLAIN = {"Id": CID + "0" * 52, "HostConfig": {"Privileged": False, "NetworkMode": "bridge", "PidMode": ""}, "Mounts": []}


def _rm(cid: str) -> None:
    subprocess.run(["docker", "rm", "-f", cid], check=False, capture_output=True)


@pytest.mark.docker
@pytest.mark.parametrize("args,want", [
    ((), "ok"),
    (("--privileged",), "no:privileged"),  # the one privileged container: no mounts, removed by id below
    (("--network", "host"), "no:host_network"),
    (("--pid", "host"), "no:host_pid"),
    (("--cap-add", "SYS_ADMIN"), "no:cap_add"),
    (("--ipc", "host"), "no:host_ipc"),
    (("--security-opt", "seccomp=unconfined"), "no:unconfined"),
    (("--mount", "type=tmpfs,target=/x"), "no:mount"),  # in Mounts; `--tmpfs` lives in HostConfig.Tmpfs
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
    assert isolation_of(PLAIN, CID) == "ok"
    bind = {**PLAIN, "Mounts": [{"Type": "bind", "Source": "/x", "Destination": "/y"}]}
    assert isolation_of(bind, CID) == "no:bind_mount"
    sock = {**PLAIN, "Mounts": [{"Type": "volume", "Source": "/v/_data", "Destination": "/run/docker.sock"}]}
    assert isolation_of(sock, CID) == "no:docker_socket"
    hc = PLAIN["HostConfig"]
    for change, code in (({"Mounts": [{"Type": "volume", "Source": "v", "Destination": "/d"}]}, "no:mount"),
                         ({"Mounts": [{"Type": "tmpfs", "Source": "", "Destination": "/x"}]}, "no:mount"),
                         ({"HostConfig": {**hc, "CapAdd": ["SYS_ADMIN"]}}, "no:cap_add"),
                         ({"HostConfig": {**hc, "Devices": [{"PathOnHost": "/dev/kmsg"}]}}, "no:device"),
                         ({"HostConfig": {**hc, "IpcMode": "host"}}, "no:host_ipc"),
                         ({"HostConfig": {**hc, "UTSMode": "host"}}, "no:host_uts"),
                         ({"HostConfig": {**hc, "UsernsMode": "host"}}, "no:host_userns"),
                         ({"HostConfig": {**hc, "SecurityOpt": ["apparmor=unconfined"]}}, "no:unconfined"),
                         ({"HostConfig": {**hc, "SecurityOpt": ["label=disable"]}}, "no:unconfined"),
                         ({"HostConfig": {**hc, "SecurityOpt": ["label:disable"]}}, "no:unconfined"),
                         ({"HostConfig": {**hc, "NetworkMode": "container:ab12"}}, "no:shared_namespace"),
                         ({"HostConfig": {**hc, "PidMode": "container:ab12"}}, "no:shared_namespace"),
                         ({"HostConfig": {**hc, "IpcMode": "container:ab12"}}, "no:shared_namespace"),
                         ({"HostConfig": {**hc, "CapAdd": None, "Devices": [], "SecurityOpt": None,
                                          "IpcMode": "private", "Tmpfs": {"/small": "size=1m"}}}, "ok")):
        assert isolation_of({**PLAIN, **change}, CID) == code, change
    for bad in (None, {}, [], {"HostConfig": {}, "Mounts": []}, {**PLAIN, "Mounts": None},
                {**PLAIN, "HostConfig": {**PLAIN["HostConfig"], "Privileged": None}}):
        assert isolation_of(bad, CID) != "ok", bad
    for cid in ("gavel-box", "AB12CD34EF56", "", "cd34", CID + "0" * 53):  # a name, upper case, empty, not a prefix
        assert isolation_of(PLAIN, cid) == "no:not_an_id", cid


@pytest.mark.docker
def test_docker_isolation_by_name_is_not_an_id():
    """A name can be re-pointed at another container later: only the id is trusted."""
    name = f"gavel-test-{uuid.uuid4().hex[:12]}"
    cid = start_test_container(args=("--name", name))
    try:
        assert docker_isolation(name) == "no:not_an_id"
        assert docker_isolation(cid[:12]) == "ok"
    finally:
        _rm(cid)

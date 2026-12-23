"""M3 C: servers.writable_target, the targets whose writes pass unelevated and close by class."""

import dataclasses

import pytest
from target.conftest import write_ssh_config

from gavel.replay.source import _servers
from gavel.tools.servers import ServerSpec, target_spec, writable_target

HOST_KEY = "SHA256:" + "A" * 43


def _docker(monkeypatch, isolation: str) -> ServerSpec:
    from gavel.target import docker
    monkeypatch.setattr(docker, "docker_isolation", lambda cid: isolation)  # no docker here
    return target_spec("docker", container_id="c1", home="/work/h", image_digest="sha256:ab")


def _ssh(tmp_path, mode: str) -> ServerSpec:
    cfg = write_ssh_config(tmp_path / "ssh_config", 2222, tmp_path / "key", tmp_path / "known_hosts")
    return target_spec("ssh", host="gavel-test", host_key=HOST_KEY, home="/home/gavel/w", mode=mode,
                       control_dir="/nonexistent/gt-x", ssh_config=str(cfg))


def _replayed(launch: dict, impl: str = "target") -> ServerSpec:
    (spec,) = _servers({"port": {"servers": [{"name": "gavel-target", "impl": impl, "package": "gavel.target",
                                              "commit": None, "launch": launch}]}})
    return spec


def test_docker_isolation_ok_is_writable(monkeypatch):
    spec = _docker(monkeypatch, "ok")
    assert dict(spec.launch)["isolation"] == "ok" and writable_target(spec)
    replayed = _replayed(spec.fingerprint()["launch"])
    assert replayed.argv == () and replayed.replayed and writable_target(replayed)


def test_ssh_disposable_is_writable(tmp_path):
    assert writable_target(_ssh(tmp_path, "disposable"))


@pytest.mark.parametrize("isolation", ["no:privileged", "no:inspect"])
def test_docker_not_isolated_is_not_writable(monkeypatch, isolation):
    spec = _docker(monkeypatch, isolation)
    assert not writable_target(spec) and not writable_target(_replayed(spec.fingerprint()["launch"]))


def test_docker_edited_argv_is_not_writable(monkeypatch):
    spec = _docker(monkeypatch, "ok")
    assert not writable_target(dataclasses.replace(spec, argv=(*spec.argv, "--x")))


def test_ssh_real_is_not_writable(tmp_path):
    assert not writable_target(_ssh(tmp_path, "real"))


@pytest.mark.parametrize("undo,snapshot", [("snapshot", "R1/1"), ("none:too_large", "")])
def test_local_is_not_writable(undo, snapshot):
    assert not writable_target(_replayed({"kind": "local", "undo": undo, "snapshot": snapshot}))


def test_impl_test_is_not_writable():
    assert not writable_target(_replayed({"kind": "docker", "isolation": "ok"}, impl="test"))


def test_replayed_docker_record_without_isolation_is_not_writable():
    """A run recorded before M3 C has the four old facts: not writable in replay, as it was not live."""
    assert not writable_target(_replayed({"kind": "docker", "container": "c1", "image_digest": "sha256:ab",
                                          "home": "/work/h"}))


@pytest.mark.parametrize("isolation", ["", "maybe", "OK"])
def test_docker_isolation_fact_must_be_ok_or_no(monkeypatch, isolation):
    from gavel.tools.servers import target_launch_ok
    spec = _docker(monkeypatch, "ok")
    launch = tuple((k, isolation if k == "isolation" else v) for k, v in spec.launch)
    assert not target_launch_ok(dataclasses.replace(spec, launch=launch))
    assert target_launch_ok(spec) and target_launch_ok(_docker(monkeypatch, "no:privileged"))

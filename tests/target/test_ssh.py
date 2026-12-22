import asyncio
import os
import shutil
import subprocess
import tempfile
import time
import uuid

import pytest

from gavel.target import ssh
from gavel.target.base import TargetError, TargetGone
from gavel.target.ssh import SshTarget

from .conftest import (
    SSH,
    _docker,
    _stray_sleeps,
    _until,
    close_ssh,
    open_ssh,
    start_sshd,
    write_ssh_config,
)

docker = pytest.mark.docker


def _g(config) -> list[tuple[str, str]]:
    out = subprocess.run([SSH, "-F", str(config), "-G", "gavel-test"], stdin=subprocess.DEVNULL, check=True,
                         capture_output=True, text=True).stdout
    return [tuple(line.split(" ", 1)) for line in out.splitlines() if " " in line]


@docker
def test_test_config_is_isolated(sshd_host):
    tmp = sshd_host.config.parent
    g = _g(sshd_host.config)
    assert [v for k, v in g if k == "identityfile"] == [f"{tmp}/key"]
    assert dict(g)["identityagent"] == "none"
    assert dict(g)["userknownhostsfile"] == f"{tmp}/known_hosts"
    assert dict(g)["globalknownhostsfile"] == "/dev/null"


@docker
async def test_exec_round_trip(ssh_target):
    r = await ssh_target.exec(["printf", "%s|", "a b", "it's", "$HOME", "-n", "x\ny"], cwd=ssh_target.home,
                              timeout_s=10)
    assert r.exit_code == 0 and r.stdout.head == b"a b|it's|$HOME|-n|x\ny|"


@docker
async def test_stdin_bytes_arrive_exactly(ssh_target):
    data = os.urandom(1 << 20)
    r = await ssh_target.exec(["cat"], cwd=ssh_target.home, timeout_s=30, stdin=data, keep_bytes=1 << 20)
    assert r.stdout.head == data


@docker
async def test_timeout_is_124_and_leaves_no_orphan(ssh_target, sshd_host):
    r = await ssh_target.exec(["sh", "-c", "sleep 3001 & sleep 60"], cwd=ssh_target.home, timeout_s=2)
    assert r.exit_code == 124 and r.timed_out
    assert _until(lambda: not _stray_sleeps(sshd_host.container_id), 40)


@docker
async def test_cwd_missing(ssh_target):
    with pytest.raises(TargetError) as e:
        await ssh_target.exec(["true"], cwd="/nope", timeout_s=5)
    assert e.value.code == "cwd_missing"


@docker
async def test_connection_lost_is_target_gone(sshd_host, tmp_path):
    other = start_sshd(tmp_path, sshd_host.key)
    t = None
    try:
        t = open_ssh(other, None)
        call = asyncio.ensure_future(t.exec(["sleep", "120"], cwd="/", timeout_s=300))
        await asyncio.sleep(1)
        _docker("kill", other.container_id)
        start = time.monotonic()
        with pytest.raises(TargetGone):
            await asyncio.wait_for(call, 60)
        assert time.monotonic() - start < 60
    finally:
        subprocess.run(["docker", "rm", "-f", other.container_id], capture_output=True, check=False)  # noqa: ASYNC221 - test clean-up
        if t is not None:
            await close_ssh(t)


@docker
def test_no_access_fails_fast(sshd_host, tmp_path):
    tmp = sshd_host.config.parent
    cfg = write_ssh_config(tmp_path / "cfg", sshd_host.port, tmp / "other_key", sshd_host.known_hosts)
    start = time.monotonic()
    with pytest.raises(TargetGone, match="Permission denied"):
        open_ssh(sshd_host, None, config=cfg)
    assert time.monotonic() - start < 15


@docker
def test_unknown_host_key_refused(sshd_host, tmp_path):
    (tmp_path / "empty").write_text("")
    cfg = write_ssh_config(tmp_path / "cfg", sshd_host.port, sshd_host.key, tmp_path / "empty")
    with pytest.raises(TargetGone, match="host not in known_hosts"):
        open_ssh(sshd_host, None, config=cfg)


@docker
def test_startup_output_refused(sshd_host):
    cid = sshd_host.container_id
    _docker("exec", "-u", "gavel", cid, "sh", "-c", "printf 'echo hello\\n' > ~/.bashrc")
    try:
        with pytest.raises(TargetGone, match="remote start-up files print output"):
            open_ssh(sshd_host, None)
    finally:
        _docker("exec", "-u", "gavel", cid, "sh", "-c", "cp /etc/skel/.bashrc ~/.bashrc")


def test_posix_shell():
    assert all(ssh._posix_shell(n) for n in ("/bin/bash", "/usr/bin/zsh", "sh", "dash"))
    assert not any(ssh._posix_shell(n) for n in ("/usr/bin/fish", "/bin/tcsh", ""))


@docker
def test_non_posix_login_shell_refused(sshd_host, monkeypatch):
    monkeypatch.setattr(ssh, "_posix_shell", lambda name: False)
    with pytest.raises(TargetGone, match="remote login shell is not POSIX: /bin/bash"):
        open_ssh(sshd_host, None)


@docker
async def test_identity(ssh_target, sshd_host):
    pub = sshd_host.config.parent / "host_key.pub"
    fp = subprocess.run(["/usr/bin/ssh-keygen", "-l", "-f", str(pub)], check=True, capture_output=True,  # noqa: ASYNC221
                        text=True).stdout.split()[1]
    assert ssh_target.identity["host_key"] == fp and fp.startswith("SHA256:")
    assert ssh_target.identity["alias"] == "gavel-test"
    assert ssh_target.identity["uname"].startswith("Linux")
    assert ssh_target.home.startswith("/home/gavel/w/") and ssh_target.disposable


@docker
async def test_disposable_needs_the_marker(sshd_host, tmp_path):
    other = start_sshd(tmp_path, sshd_host.key)
    try:
        _docker("exec", "-u", "root", other.container_id, "rm", "/etc/gavel-disposable")
        with pytest.raises(TargetGone, match="host is not marked disposable"):
            open_ssh(other, None, disposable=True)
        t = open_ssh(other, None)
        assert not t.disposable and t.home == "/home/gavel"
        await close_ssh(t)
    finally:
        subprocess.run(["docker", "rm", "-f", other.container_id], capture_output=True, check=False)  # noqa: ASYNC221 - test clean-up


@docker
async def test_control_socket_removed_on_close(ssh_target):
    sock = f"{ssh_target.control_dir}/m"
    assert os.path.exists(sock)
    await ssh_target.close()
    assert not os.path.lexists(sock)
    await ssh_target.close()  # idempotent, never raises


def test_control_dir_too_long_refused():
    base = tempfile.mkdtemp(prefix="gt-")
    try:
        long = os.path.join(base, "x" * (85 - len(os.fsencode(base)) - 1))
        os.mkdir(long, 0o700)
        assert len(os.fsencode(long)) == 85
        with pytest.raises(ValueError, match="104"):
            SshTarget("gavel-test", None, control_dir=long)
    finally:
        shutil.rmtree(base)


def test_bad_alias_refused():
    with pytest.raises(ValueError):
        SshTarget("-oProxyCommand=x", None, control_dir=f"/nonexistent/{uuid.uuid4().hex}")


def test_control_dir_must_be_private(tmp_path):
    base = tempfile.mkdtemp(prefix="gt-")
    try:
        os.chmod(base, 0o755)
        with pytest.raises(ValueError):
            SshTarget("gavel-test", None, control_dir=base)
    finally:
        shutil.rmtree(base)


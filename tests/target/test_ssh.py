import asyncio
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid

import pytest

from gavel.target import ssh
from gavel.target.base import TargetError, TargetGone
from gavel.target.snippets import STAT, WRITE
from gavel.target.ssh import SshTarget

from .conftest import (
    SSH,
    _docker,
    _stray_sleeps,
    _until,
    close_ssh,
    open_ssh,
    refused_ssh,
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
@pytest.mark.parametrize("line", ["echo hello", "printf '\\377\\n'"], ids=["text", "not_utf8"])
def test_startup_output_refused(sshd_host, line):
    cid = sshd_host.container_id
    _docker("exec", "-u", "gavel", cid, "sh", "-c", f"printf '%s\\n' {shlex.quote(line)} > ~/.bashrc")
    try:
        refused_ssh(sshd_host, None, "remote start-up files print output")
    finally:
        _docker("exec", "-u", "gavel", cid, "sh", "-c", "cp /etc/skel/.bashrc ~/.bashrc")


@docker
def test_missing_home_refused(sshd_host):
    refused_ssh(sshd_host, "/home/gavel/nope", "home folder not found: /home/gavel/nope")


def test_posix_shell():
    assert all(ssh._posix_shell(n) for n in ("/bin/bash", "/usr/bin/zsh", "sh", "dash"))
    assert not any(ssh._posix_shell(n) for n in ("/usr/bin/fish", "/bin/tcsh", ""))


@docker
def test_non_posix_login_shell_refused(sshd_host, monkeypatch):
    monkeypatch.setattr(ssh, "_posix_shell", lambda name: False)
    refused_ssh(sshd_host, None, "remote login shell is not POSIX: /bin/bash")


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
        refused_ssh(other, None, "host is not marked disposable", disposable=True)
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


def test_control_dir_of_84_bytes_accepted():
    base = tempfile.mkdtemp(prefix="gt-")
    try:
        ok = os.path.join(base, "x" * (84 - len(os.fsencode(base)) - 1))
        os.mkdir(ok, 0o700)
        assert len(os.fsencode(ok)) == 84
        ssh._check_control_dir(ok)
    finally:
        shutil.rmtree(base)


def _keys(tmp_path, *names):
    for n in names:
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "rsa" if n.startswith("rsa") else "ed25519", "-N", "",
                        "-C", n, "-f", str(tmp_path / n)], check=True, capture_output=True)
    return {n: " ".join((tmp_path / f"{n}.pub").read_text().split()[:2]) for n in names}


def _fp(tmp_path, name):
    return subprocess.run(["/usr/bin/ssh-keygen", "-l", "-f", str(tmp_path / f"{name}.pub")], check=True,
                          capture_output=True, text=True).stdout.split()[1]


def _g_text(*files, port="2222"):
    return (f"hostname 127.0.0.1\nport {port}\nuserknownhostsfile {' '.join(map(str, files))}\n"
            "globalknownhostsfile /dev/null\n")


def test_known_key_prefers_ed25519_and_skips_revoked(tmp_path):
    k = _keys(tmp_path, "ed_revoked", "rsa", "ed")
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(f"@revoked [127.0.0.1]:2222 {k['ed_revoked']}\n[127.0.0.1]:2222 {k['rsa']}\n")
    b.write_text(f"[127.0.0.1]:2222 {k['ed']}\n")
    assert ssh._known_key(_g_text(a)) == _fp(tmp_path, "rsa")             # revoked never chosen, RSA the fallback
    assert ssh._known_key(_g_text(a, b)) == _fp(tmp_path, "ed")           # ED25519 wins over an earlier RSA


def test_known_key_refusals(tmp_path):
    k = _keys(tmp_path, "ca")
    ca, other = tmp_path / "ca_hosts", tmp_path / "other"
    ca.write_text(f"@cert-authority [127.0.0.1]:2222 {k['ca']}\n")
    other.write_text(f"[127.0.0.9]:2222 {k['ca']}\n127.0.0.1 {k['ca']}\n")  # wrong host; port 22 form
    with pytest.raises(TargetGone, match="certificate authority"):
        ssh._known_key(_g_text(ca))
    with pytest.raises(TargetGone, match="host not in known_hosts"):
        ssh._known_key(_g_text(other))
    assert ssh._known_key(_g_text(other, port="22")) == _fp(tmp_path, "ca")


@docker
async def test_killed_write_leaves_old_file_and_no_temp(ssh_target, sshd_host):
    t, path = ssh_target, f"{ssh_target.home}/k"
    await t.write_bytes(path, b"old")
    proc = await asyncio.create_subprocess_exec(
        *t._ssh(t.host, "--", shlex.join(["/bin/sh", "-c", WRITE, "gavel", path, "10000000"])),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    proc.stdin.write(b"x" * 1_000_000)
    await proc.stdin.drain()
    ls = ["docker", "exec", "-u", "gavel", sshd_host.container_id, "ls", "-A", t.home]
    names = lambda: subprocess.run(ls, capture_output=True, text=True, check=False).stdout.split()
    assert await asyncio.to_thread(_until, lambda: any(n.startswith(".gavel.") for n in names()), 50)  # mid-write
    proc.kill()                                             # the ssh client dies mid-stream: stdin ends short
    await proc.wait()
    assert _until(lambda: names() == ["k"], 50)
    assert subprocess.run(["docker", "exec", sshd_host.container_id, "cat", path],  # noqa: ASYNC221
                          capture_output=True, check=True).stdout == b"old"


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



@docker
async def test_ssh_exec_writes_nothing_to_tmp(ssh_target, sshd_host):
    t = ssh_target
    await t.write_bytes(f"{t.home}/f", b"x")
    ls = lambda: _docker("exec", sshd_host.container_id, "ls", "-A", "/tmp")
    before = await asyncio.to_thread(ls)
    await t.read_bytes(f"{t.home}/f", max_bytes=10)
    await t._snippet(STAT, f"{t.home}/f", n_fields=0)
    r = await t.exec(["ls", "-A", "/tmp"], cwd=t.home, timeout_s=10)  # nothing in /tmp while it runs either
    assert r.stdout.head.decode().strip() == before and await asyncio.to_thread(ls) == before

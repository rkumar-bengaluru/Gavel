import asyncio
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from gavel.target import ssh
from gavel.target.base import TargetError, TargetGone
from gavel.target.local import LocalTarget
from gavel.target.snippets import STAT, WRITE
from gavel.target.ssh import SshTarget
from gavel.target.tools import ToolSession

from .conftest import (
    _TESTS,
    SSH,
    StdioSession,
    _docker,
    _stray_sleeps,
    _until,
    close_ssh,
    control_dir,
    open_ssh,
    record,
    record_master,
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


def test_control_dir_holding_a_socket_refused():
    """A stale or concurrent master would run the new target's commands on another host: refused, never removed."""
    base = tempfile.mkdtemp(prefix="gt-")
    try:
        Path(base, "m").write_text("")
        with pytest.raises(ValueError, match="control_dir already holds a control socket"):
            SshTarget("gavel-test", None, control_dir=base)
        assert os.path.lexists(f"{base}/m")
    finally:
        shutil.rmtree(base)


def test_known_key_two_keys_of_one_type_refused(tmp_path):
    k = _keys(tmp_path, "ed1", "ed2")
    a = tmp_path / "a"
    a.write_text(f"[127.0.0.1]:2222 {k['ed1']}\n[127.0.0.1]:2222 {k['ed2']}\n")
    with pytest.raises(TargetGone, match="more than one known host key"):
        ssh._known_key(_g_text(a))
    a.write_text(f"[127.0.0.1]:2222 {k['ed1']}\n[127.0.0.1]:2222 {k['ed1']}\n")  # the same key twice is one key
    assert ssh._known_key(_g_text(a)) == _fp(tmp_path, "ed1")


def test_second_probe_failure_has_its_own_message():
    t = object.__new__(SshTarget)
    t.host, t.identity = "gavel-test", {}
    answers = iter([SimpleNamespace(stdout="/bin/bash\n", returncode=0),
                    SimpleNamespace(stdout="", returncode=127)])
    t._run = lambda remote: next(answers)
    with pytest.raises(TargetGone, match="remote start-up probe failed: exit 127"):
        t._start(None, False)


def test_ssh_session_needs_real_or_disposable():
    target = SimpleNamespace(kind="ssh", home="/home/gavel", disposable=False, identity={"uname": "Linux x"})
    with pytest.raises(ValueError, match="ssh needs real=True or a proven-disposable target"):
        ToolSession(target, None)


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


# --- real-server mode (Task 3) ---------------------------------------------------------------------------------------

_REAL_SETUP = r"""
set -e
mkdir -p "$1" && cd "$1"
echo hello > f.txt
mkdir -p .ssh sub/.ssh .config/gcloud plain real/private
echo key > .ssh/authorized_keys; echo x > sub/.ssh/x; echo x > sub/.envrc; echo x > .env; echo x > .env.local
echo x > .config/gcloud/creds; echo x > plain/f; echo x > real/private/k; echo ok > real/ok
ln -s /etc out; ln -s plain .docker; ln -s real lnk; ln -s .env.d plain2
mkdir -p .env.d sub/.env.d .SSH; echo x > .env.d/x; echo x > sub/.env.d/secret; echo upper > .SSH/k
printf 'nl\n' > "a
b"
printf 'end\n' > "c
"
"""


@pytest.fixture
def real_home(sshd_host):
    """A fresh home with credential folders, symlinks and an outside root /srv/<u>/app (and its sibling app2)."""
    u = uuid.uuid4().hex
    home, srv = f"/home/gavel/w/{u}", f"/srv/{u}"
    cid = sshd_host.container_id
    _docker("exec", "-u", "root", cid, "sh", "-c",
            f"mkdir -p {srv}/app {srv}/app2 && echo app > {srv}/app/f && echo x > {srv}/app2/x && chown -R gavel {srv}")
    _docker("exec", "-u", "gavel", cid, "sh", "-c", _REAL_SETUP, "gavel", home)
    return SimpleNamespace(home=home, srv=srv)


async def _real_server(host, home, *, allow=(), deny=()) -> StdioSession:
    d = control_dir(host.config)
    argv = [sys.executable, f"{_TESTS}/ssh_real_server.py", str(host.config), d, home,
            *[x for r in allow for x in ("--allow", r)], *[x for r in deny for x in ("--deny", r)]]
    err = host.config.parent / f"real-{uuid.uuid4().hex}.err"
    with open(err, "wb") as f:  # noqa: ASYNC230 - a local file opened once, before the server starts
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=f)
    record(proc.pid)
    s = await StdioSession(proc, SimpleNamespace(pids=[], home=home), None, err).start()
    record_master(d, str(host.config))
    return s


@pytest.fixture
async def real_server(sshd_host, real_home):
    h = real_home
    s = await _real_server(sshd_host, h.home, allow=(f"{h.srv}/app",), deny=(f"{h.home}/lnk/private",))
    try:
        yield s
    finally:
        await s.close()


def _code(out) -> str | None:
    return out.facts.get("error_code")


@docker
async def test_real_lists_only_the_four_read_tools(real_server):
    await real_server._send({"jsonrpc": "2.0", "id": 99, "method": "tools/list"})
    m = await real_server._answer(99, 30)
    assert [t["name"] for t in m["result"]["tools"]] == ["read_file", "list_dir", "stat", "disk_free"]


@docker
async def test_real_refuses_shell_and_writes(real_server, sshd_host):
    s, home = real_server, real_server.home
    for out in (await s.shell("touch made"), await s.write_file("made", "x"),
                await s.edit_file("f.txt", "hello", "bye")):
        assert out.is_error and "do not match the schema" in out.text  # unlisted: today's schema error
    ls = _docker("exec", "-u", "gavel", sshd_host.container_id, "ls", "-A", home).split()
    assert "made" not in ls
    assert _docker("exec", sshd_host.container_id, "cat", f"{home}/f.txt") == "hello"


@docker
@pytest.mark.parametrize(("tool", "path", "code"), [
    ("read_file", "/etc/hostname", "permission_denied"),
    ("read_file", "../../etc/passwd", "permission_denied"),
    ("read_file", "/nonexistent/x", "permission_denied"),
    ("read_file", "out/hostname", "symlink_refused"),
    ("stat", ".ssh", "permission_denied"),
    ("read_file", ".ssh/authorized_keys", "permission_denied"),
    ("list_dir", ".ssh", "permission_denied"),
    ("read_file", "sub/.ssh/x", "permission_denied"),
    ("read_file", ".env", "permission_denied"),
    ("read_file", ".env.local", "permission_denied"),
    ("read_file", ".env/x", "permission_denied"),             # R5: `.env*` as any component
    ("read_file", "sub/.env.d/secret", "permission_denied"),
    ("list_dir", ".env.d", "permission_denied"),
    ("list_dir", ".ssh/", "permission_denied"),                # a trailing slash changes nothing
    ("read_file", "lnk/", "is_directory"),
    ("read_file", "sub/.envrc", "permission_denied"),
    ("read_file", ".config/gcloud/creds", "permission_denied"),
    ("read_file", ".docker/f", "permission_denied"),         # a credential name that is a symlink to a plain folder
    ("read_file", "real/private/k", "permission_denied"),    # a deny entry given through the symlink lnk
    ("read_file", "lnk/private/k", "permission_denied"),
    ("read_file", "SRV/app2/x", "permission_denied"),        # a sibling sharing the root's prefix
    ("disk_free", "/", "permission_denied"),
    ("read_file", "plain2/x", "permission_denied"),          # R5 on the resolved path only: plain2 -> .env.d
])
async def test_real_refusals(real_server, real_home, tool, path, code):
    out = await getattr(real_server, tool)(path.replace("SRV", real_home.srv))
    assert out.is_error and _code(out) == code, out.text


@docker
async def test_real_case_matters_on_linux(real_server, real_home):
    """/SRV/<U>/app/f is not the root /srv/<u>/app on Linux (fold=False); a folding session would take it."""
    from gavel.target.roots import inside
    path, root = f"{real_home.srv.upper()}/app/f", f"{real_home.srv}/app"
    assert inside(path, root, fold=True) and not inside(path, root, fold=False)
    out = await real_server.read_file(path)
    assert out.is_error and _code(out) == "permission_denied" and "outside the allowed roots" in out.text, out.text


@docker
async def test_real_reads_inside_the_roots(real_server, real_home):
    s = real_server
    assert "hello" in (await s.read_file("f.txt")).text
    assert "ok" in (await s.read_file("lnk/ok")).text                 # an in-root symlink is followed
    out = await s.read_file(f"{real_home.srv}/app/f")                   # an allowed root outside home
    assert not out.is_error and "app" in out.text
    assert not (await s.stat("f.txt")).is_error and not (await s.disk_free(".")).is_error
    lines = (await s.list_dir(".")).text.splitlines()
    assert {"denied .ssh", "denied .env", "denied .env.local", "denied .env.d", "denied .docker"} <= set(lines)
    assert "f 6 f.txt" in lines and not any(".ssh" in x and not x.startswith("denied") for x in lines)


@docker
async def test_real_newline_names_and_case(real_server):
    s = real_server
    assert "nl" in (await s.read_file("a\nb")).text      # REALPATH trims exactly one newline
    assert "end" in (await s.read_file("c\n")).text
    out = await s.read_file(".SSH/k")                    # named: fold=False on Linux, so .SSH is not .ssh
    assert not out.is_error and "upper" in out.text


@docker
async def test_real_session_start_refusals(sshd_host, real_home):
    t = open_ssh(sshd_host, real_home.home)
    try:
        for kw, match in [({"allowed_roots": ("/nonexistent",)}, "/nonexistent"),
                          ({"deny": (f"{real_home.home}/nope",)}, "nope"),
                          ({"allowed_roots": ("/srv/a,b",)}, ",")]:
            with pytest.raises(ValueError, match=match):
                ToolSession(t, None, real=True, **kw)
    finally:
        await close_ssh(t)


def test_real_only_on_ssh(tmp_path):
    local = LocalTarget(str(tmp_path), scratch=str(tmp_path), unsandboxed_for_tests=True)
    for target in (local, SimpleNamespace(kind="docker", home="/work")):
        with pytest.raises(ValueError):
            ToolSession(target, (str(tmp_path),) if target is local else None, real=True)


@docker
async def test_real_close_makes_no_target_exec_and_ends_the_master(sshd_host, real_home):
    t = open_ssh(sshd_host, real_home.home)
    s = ToolSession(t, None, real=True)
    assert not (await s.read_file("f.txt")).is_error
    calls = []
    real_exec = t.exec

    async def counting(*a, **kw):
        calls.append(a)
        return await real_exec(*a, **kw)

    t.exec = counting
    await s.close()
    assert calls == [] and not os.path.lexists(f"{t.control_dir}/m")
    shutil.rmtree(t.control_dir, ignore_errors=True)


@docker
async def test_real_reads_write_nothing(sshd_host, real_home):
    snap = lambda: _docker("exec", sshd_host.container_id, "sh", "-c",
                           f"find /tmp {real_home.home} -printf '%p %y %s %T@\\n' | sort")
    before = await asyncio.to_thread(snap)
    t = open_ssh(sshd_host, real_home.home)
    s = ToolSession(t, None, real=True, allowed_roots=(f"{real_home.srv}/app",))
    try:
        for out in (await s.read_file("f.txt"), await s.list_dir("."), await s.stat("f.txt"),
                    await s.disk_free("."), await s.read_file(f"{real_home.srv}/app/f")):
            assert not out.is_error, out.text
        await s.read_file(".ssh/authorized_keys")
        for name, out in [("shell", await s.shell("touch made")), ("write_file", await s.write_file("made", "x")),
                          ("edit_file", await s.edit_file("f.txt", "hello", "bye"))]:
            assert out.is_error and f"{name} is not available on a real server in M3" in out.text
    finally:
        await s.close()
        shutil.rmtree(t.control_dir, ignore_errors=True)
    assert await asyncio.to_thread(snap) == before


def test_guard_needs_a_tmp_config(tmp_path):
    from . import conftest
    before = list(conftest._BAD_ARGV)
    try:
        for argv in (["/usr/bin/ssh", "-G", "h"], ["/usr/bin/ssh", "-F", os.path.expanduser("~/.ssh/config"), "-G", "h"],
                     ["/usr/bin/ssh", "-G", "h", "-F"], ["/usr/bin/ssh", "-F", "/dev/null", "-G", "h"],
                     ["/usr/bin/ssh-keygen", "-l", "-f", "/etc/ssh/x.pub"]):
            with pytest.raises(AssertionError, match="refused"):
                conftest._check_argv(argv)
        conftest._check_argv(["/usr/bin/ssh", "-F", str(tmp_path / "cfg"), "-G", "h"])  # never run: checked only
    finally:
        conftest._BAD_ARGV[:] = before  # the refusals above were the test's own

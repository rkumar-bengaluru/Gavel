import asyncio
import dataclasses
import inspect
import os
import pathlib

import pytest

from gavel.target.base import (
    ERROR_CODES,
    KEEP_BYTES,
    Captured,
    ExecResult,
    ReadResult,
    TargetError,
    TargetGone,
    check_env,
    check_timeout,
)
from gavel.target.local import LocalTarget
from gavel.target.remote import REMOTE
from gavel.target.snippets import DISK_FREE, LIST_DIR, READ_LINES, STAT, WRITE, parse_status

from .conftest import make_target, start_test_container


@pytest.fixture(params=["local", pytest.param("docker", marks=pytest.mark.docker),
                        pytest.param("ssh", marks=pytest.mark.docker)])
def target(request, tmp_path):
    return make_target(request, tmp_path)


def test_error_codes_are_fixed():
    assert ERROR_CODES == {"not_found", "permission_denied", "is_directory", "not_a_directory", "symlink_refused",
                           "no_space", "io_error", "cwd_missing", "cwd_outside_roots", "bad_arg",
                           "sandbox_denied"}


def test_target_error_rejects_unknown_code():
    with pytest.raises(ValueError):
        TargetError("nope", "x")


def test_results_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        ReadResult(b"", 0, False).size = 1


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 0, 1801])
def test_check_timeout_refuses(bad):
    with pytest.raises(TargetError) as e:
        check_timeout(bad)
    assert e.value.code == "bad_arg"


def test_check_timeout_rounds_up():
    assert (check_timeout(0.2), check_timeout(120), check_timeout(1800)) == (1, 120, 1800)


def test_check_env_refuses_bad_names():
    with pytest.raises(TargetError):
        check_env({"a-b": "x"})
    with pytest.raises(TargetError):
        check_env({"lower": "x"})  # the plan's rule: ^[A-Z_][A-Z0-9_]*$
    assert check_env({"LANG": "C"}) == {"LANG": "C"}


def test_captured_omitted():
    assert Captured(b"a" * 10, b"b" * 10, 100).omitted == 80


async def test_exec_returns_exit_and_output(target):
    r = await target.exec(["/bin/sh", "-c", "printf out; printf err >&2; exit 3"], cwd=target.home, timeout_s=10)
    assert (r.exit_code, r.stdout.head, r.stderr.head, r.timed_out) == (3, b"out", b"err", False)


async def test_exec_keeps_head_and_tail_only(target):
    r = await target.exec(["/bin/sh", "-c", "head -c 1000000 /dev/zero | tr '\\0' a; printf END"],
                          cwd=target.home, timeout_s=30)
    assert r.stdout.total == 1000003 and len(r.stdout.head) == len(r.stdout.tail) == KEEP_BYTES
    assert r.stdout.tail.endswith(b"END")


async def test_exec_small_keep_bytes_and_whole_stream(target):
    r = await target.exec(["/bin/sh", "-c", "printf 0123456789"], cwd=target.home, timeout_s=10, keep_bytes=5)
    assert (r.stdout.head, r.stdout.tail, r.stdout.total) == (b"0123456789", b"", 10)
    r = await target.exec(["/bin/sh", "-c", "printf 0123456789A"], cwd=target.home, timeout_s=10, keep_bytes=5)
    assert (r.stdout.head, r.stdout.tail, r.stdout.total) == (b"01234", b"6789A", 11)


async def test_exec_timeout_is_a_result(target):
    r = await target.exec(["/bin/sh", "-c", "sleep 30"], cwd=target.home, timeout_s=1)
    assert r.timed_out and r.exit_code == 124 and r.duration_s < 15


async def test_exec_refuses_bad_timeout(target):
    with pytest.raises(TargetError):
        await target.exec(["true"], cwd=target.home, timeout_s=float("inf"))


async def test_read_missing_directory_and_parent_file(target):
    await target.write_bytes(f"{target.home}/f", b"x")
    for path, code in [(f"{target.home}/nope", "not_found"), (target.home, "is_directory"),
                       (f"{target.home}/f/g", "not_a_directory")]:
        with pytest.raises(TargetError) as e:
            await target.read_bytes(path, max_bytes=10)
        assert e.value.code == code


async def test_read_empty_and_cap(target):
    await target.write_bytes(f"{target.home}/e", b"")
    assert await target.read_bytes(f"{target.home}/e", max_bytes=10) == ReadResult(b"", 0, False)
    await target.write_bytes(f"{target.home}/f", b"x" * 100)
    assert await target.read_bytes(f"{target.home}/f", max_bytes=100) == ReadResult(b"x" * 100, 100, False)
    assert await target.read_bytes(f"{target.home}/f", max_bytes=40) == ReadResult(b"x" * 40, 100, True)


async def test_write_creates_parents(target):
    w = await target.write_bytes(f"{target.home}/a/b/c.txt", b"one")
    assert w.created
    assert not (await target.write_bytes(f"{target.home}/a/b/c.txt", b"two")).created


async def test_write_refusals(target):
    await target.write_bytes(f"{target.home}/f", b"x")
    victim = f"{target.scratch}/victim"                 # outside home, never a system file
    await target.exec(["/bin/sh", "-c", f"printf keep > '{victim}'"], cwd="/", timeout_s=5)
    await target.exec(["ln", "-s", victim, f"{target.home}/link"], cwd=target.home, timeout_s=5)
    for path, code in [(f"{target.home}/link", "symlink_refused"), (target.home, "is_directory"),
                       (f"{target.home}/f/g", "not_a_directory")]:
        with pytest.raises(TargetError) as e:
            await target.write_bytes(path, b"y")
        assert e.value.code == code
    assert (await target.read_bytes(victim, max_bytes=10)).content == b"keep"


async def test_write_keeps_mode_and_new_file_mode(target):
    p = f"{target.home}/run.sh"
    await target.write_bytes(p, b"#!/bin/sh\n")
    await target.exec(["chmod", "755", p], cwd=target.home, timeout_s=5)
    await target.write_bytes(p, b"#!/bin/sh\necho hi\n")
    await target.write_bytes(f"{target.home}/new", b"n")
    r = await target.exec(["/bin/sh", "-c", "stat -c %a run.sh new 2>/dev/null || stat -f %Lp run.sh new"],
                          cwd=target.home, timeout_s=5)
    umask = os.umask(0)
    os.umask(umask)
    assert r.stdout.head.split() == [b"755", b"%o" % (0o666 & ~umask)]  # 644 under the usual umask 022


async def test_write_reports_broken_hardlink(target):
    await target.write_bytes(f"{target.home}/a", b"1")
    await target.exec(["ln", f"{target.home}/a", f"{target.home}/b"], cwd=target.home, timeout_s=5)
    w = await target.write_bytes(f"{target.home}/a", b"2")
    assert "hardlink" in w.metadata_dropped
    assert (await target.read_bytes(f"{target.home}/b", max_bytes=5)).content == b"1"


async def test_write_is_atomic_and_leaves_no_temp(target):
    await target.write_bytes(f"{target.home}/f", b"old")
    await target.write_bytes(f"{target.home}/f", b"new")
    names = (await target.exec(["ls", "-A", target.home], cwd=target.home, timeout_s=5)).stdout.head.split()
    assert names == [b"f"]


def test_local_refuses_without_the_test_switch(tmp_path):
    with pytest.raises(RuntimeError, match="sandbox"):
        LocalTarget(str(tmp_path), scratch=str(tmp_path))


def test_no_env_or_config_reaches_the_test_switch():
    src = inspect.getsource(LocalTarget.__init__)
    assert "os.environ" not in src and "getenv" not in src


async def test_timeout_keeps_output_already_produced(target):
    r = await target.exec(["/bin/sh", "-c", "head -c 5000 /dev/zero | tr '\\0' a; sleep 30"],
                          cwd=target.home, timeout_s=1)
    assert r.timed_out and r.stdout.total == 5000 and r.stdout.head == b"a" * 5000


async def test_escaped_descendant_cannot_hang_exec(target):
    if target.kind == "ssh":
        pytest.skip("raw exec only: an escapee holding the channel waits for the backstop; Gavel execs only its own "
                    "snippets and the shell wrapper, which detaches jobs (R3)")
    pidfile = f"{target.scratch}/orphan.pid"
    try:
        r = await target.exec(["/bin/sh", "-c", f"setsid sleep 30 & echo $! > '{pidfile}'; sleep 60"],
                              cwd=target.home, timeout_s=1)
        assert r.timed_out and r.duration_s < 10
        quick = f"setsid sleep 30 & echo $! >> '{pidfile}'; echo out; echo err >&2; exit 3"
        r = await target.exec(["/bin/sh", "-c", quick], cwd=target.home, timeout_s=20)
        # stderr also has "setsid: not found" on macOS
        assert (r.exit_code, r.stdout.head, r.timed_out) == (3, b"out\n", False) \
            and r.stderr.head.startswith(b"err\n") and r.duration_s < 5
    finally:
        if target.kind in REMOTE:  # the pidfile and the orphans live on the target, never a host pid
            await target.exec(["/bin/sh", "-c", f"kill -9 $(cat '{pidfile}')"], cwd="/", timeout_s=5)
        else:
            for pid in (pathlib.Path(pidfile).read_text().split() if os.path.exists(pidfile) else []):
                try:
                    os.kill(int(pid), 9)
                except (OSError, ValueError):
                    pass


async def test_write_survives_listxattr_failure(target, monkeypatch):
    def boom(path):
        raise OSError(95, "not supported")
    await target.write_bytes(f"{target.home}/f", b"1")
    monkeypatch.setattr(os, "listxattr", boom, raising=False)
    assert not (await target.write_bytes(f"{target.home}/f", b"2")).created


@pytest.mark.parametrize("name", ["with space.txt", "quo'te\".txt", "-dash.txt", "ünï.txt", "new\nline.txt"])
async def test_awkward_paths_round_trip(target, name):                      # Review Focus 2
    p = f"{target.home}/{name}"
    await target.write_bytes(p, b"ok")
    assert (await target.read_bytes(p, max_bytes=10)).content == b"ok"


@pytest.mark.docker
async def test_permission_denied_as_non_root(docker_target_user):
    t = docker_target_user
    await t.exec(["/bin/sh", "-c", "echo x > ro; chmod 444 ro"], cwd=t.home, timeout_s=5)
    for call in (t.write_bytes(f"{t.home}/ro", b"y"), t.read_bytes("/etc/shadow", max_bytes=10)):
        with pytest.raises(TargetError) as e:
            await call
        assert e.value.code == "permission_denied"
    assert (await t.read_bytes(f"{t.home}/ro", max_bytes=10)).content == b"x\n"


@pytest.mark.docker
async def test_disk_full_leaves_old_file_and_no_temp(target):
    if target.kind not in REMOTE:
        pytest.skip("tmpfs only in the container")
    await target.write_bytes("/small/f", b"old")
    with pytest.raises(TargetError) as e:
        await target.write_bytes("/small/f", b"x" * (2 * 1024 * 1024))
    assert e.value.code == "no_space"
    assert (await target.read_bytes("/small/f", max_bytes=10)).content == b"old"
    assert (await target.exec(["ls", "-A", "/small"], cwd="/", timeout_s=5)).stdout.head.split() == [b"f"]


def test_write_snippet_refuses_short_stdin():
    # the parser maps the snippet's "err io_error short stdin" status; the snippet test itself runs on docker below
    assert parse_status(b"err io_error short stdin\n")[0] == "err"


def test_parse_status_refuses_garbage():
    for bad in (b"", b"hello\n", b"err nope x\n"):
        with pytest.raises(TargetError) as e:
            parse_status(bad)
        assert e.value.code == "io_error"
    assert parse_status(b"ok 3 1\npayload\n") == ("ok", ["3", "1"], b"payload\n")


@pytest.mark.docker
async def test_short_stdin_is_io_error(target):
    if target.kind not in REMOTE:
        pytest.skip("snippet")
    r = await target.exec(["/bin/sh", "-c", WRITE, "gavel", f"{target.home}/s", "10"], cwd=target.home,
                          timeout_s=10, stdin=b"abc")
    assert r.stdout.head.startswith(b"err io_error")
    assert (await target.exec(["ls", "-A", target.home], cwd=target.home, timeout_s=5)).stdout.head == b""


@pytest.mark.docker
async def test_killed_write_leaves_old_file_and_no_temp(target):
    if target.kind != "docker":
        pytest.skip("snippet")
    await target.write_bytes(f"{target.home}/k", b"old")
    proc = await asyncio.create_subprocess_exec("docker", "exec", "-i", target.identity["container_id"], "/bin/sh",
                                                "-c", WRITE, "gavel", f"{target.home}/k", "1000000",
                                                stdin=asyncio.subprocess.PIPE)
    proc.stdin.write(b"x" * 1000)
    await proc.stdin.drain()
    proc.kill()                                             # the client dies mid-stream: stdin ends short
    await proc.wait()
    for _ in range(50):                                     # the snippet sees EOF and cleans up shortly after
        names = (await target.exec(["ls", "-A", target.home], cwd=target.home, timeout_s=5)).stdout.head.split()
        if names == [b"k"]:
            break
        await asyncio.sleep(0.2)
    assert names == [b"k"]
    assert (await target.read_bytes(f"{target.home}/k", max_bytes=10)).content == b"old"


@pytest.mark.docker
async def test_env_values_round_trip(target):
    if target.kind not in REMOTE:
        pytest.skip("docker -e")
    v = "a b\nc=d"
    r = await target.exec(["/bin/sh", "-c", 'printf %s "$GAVEL_T"'], cwd="/", timeout_s=5, env={"GAVEL_T": v})
    assert r.stdout.head == v.encode()


@pytest.mark.docker
async def test_exec_backstop_and_kill_after_count_as_timeout(target):
    if target.kind not in REMOTE:
        pytest.skip("timeout -k")
    r = await target.exec(["/bin/sh", "-c", "trap '' TERM; sleep 30"], cwd="/", timeout_s=1)
    assert r.timed_out and r.exit_code == 124 and r.duration_s < 15


@pytest.mark.docker
async def test_other_snippets(target):
    if target.kind not in REMOTE:
        pytest.skip("snippet")
    h = target.home
    await target.write_bytes(f"{h}/t", b"a\nb\nc")
    await target.write_bytes(f"{h}/bin", b"x\0y")
    await target.exec(["ln", "-s", "t", f"{h}/l"], cwd=h, timeout_s=5)

    async def run(snippet, *args):
        r = await target.exec(["/bin/sh", "-c", snippet, "gavel", *args], cwd="/", timeout_s=10)
        return parse_status(r.stdout.head)
    assert await run(READ_LINES, f"{h}/t", "2", "1", "100") == ("ok", ["5", "3", "0"], b"b\n")
    assert (await run(READ_LINES, f"{h}/bin", "1", "10", "100"))[1][2] == "1"
    assert (await run(READ_LINES, f"{h}/l", "1", "1", "10"))[1][0] == "symlink_refused"
    st, _, payload = await run(LIST_DIR, h)
    assert st == "ok" and sorted(payload.split(b"\0")[:-1]) == [b"f 3 bin", b"f 5 t", b"l 1 l"]
    assert (await run(LIST_DIR, f"{h}/t"))[1][0] == "not_a_directory"
    assert (await run(LIST_DIR, f"{h}/t/x"))[1][0] == "not_a_directory"
    assert (await run(LIST_DIR, f"{h}/nope"))[1][0] == "not_found"
    assert (await run(STAT, f"{h}/l"))[2].startswith(b"symbolic link|")
    assert (await run(STAT, f"{h}/t"))[2].startswith(b"regular file|5|644|")
    assert (await run(DISK_FREE, h))[0] == "ok"


@pytest.mark.docker
async def test_removed_container_raises_target_gone():
    from gavel.target.docker import DockerTarget
    cid = start_test_container()                            # a throwaway one, not the shared fixture container
    try:
        t = DockerTarget(cid, "/tmp")
        await t.write_bytes("/tmp/f", b"1")
    finally:
        await (await asyncio.create_subprocess_exec("docker", "rm", "-f", cid,
                                                    stdout=asyncio.subprocess.DEVNULL)).wait()
    for call in (t.read_bytes("/tmp/f", max_bytes=10), t.exec(["true"], cwd="/", timeout_s=5)):
        with pytest.raises(TargetGone):
            await call


@pytest.mark.docker
async def test_env_cannot_redirect_the_docker_client(target):
    if target.kind != "docker":
        pytest.skip("docker client")
    env = {"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"}
    r = await target.exec(["/bin/sh", "-c", 'printf %s "$HOME"'], cwd="/", timeout_s=5, env=env)
    assert r.stdout.head == b"/nonexistent"
    with pytest.raises(TargetError) as e:
        await target.exec(["true"], cwd="/", timeout_s=5, env={"DOCKER_HOST": "tcp://127.0.0.1:1"})
    assert e.value.code == "bad_arg"


@pytest.mark.docker
async def test_no_space_under_a_foreign_locale(target):
    if target.kind not in REMOTE:
        pytest.skip("tmpfs only in the container")
    loc = {"LANG": "fr_FR.UTF-8", "LC_ALL": "fr_FR.UTF-8"}
    r = await target.exec(["/bin/sh", "-c", WRITE, "gavel", "/small/fr", str(2 * 1024 * 1024)], cwd="/",
                          timeout_s=30, stdin=b"x" * (2 * 1024 * 1024), env=loc)
    assert r.stdout.head.startswith(b"err no_space")
    assert parse_status((await target.exec(["/bin/sh", "-c", DISK_FREE, "gavel", "/small"], cwd="/", timeout_s=5,
                                           env=loc)).stdout.head)[2].split()[:3] == [b"1B-blocks", b"Used", b"Avail"]


@pytest.mark.docker
async def test_unsearchable_parent_is_permission_denied(docker_target_user):
    with pytest.raises(TargetError) as e:
        await docker_target_user.read_bytes("/root/x", max_bytes=10)
    assert e.value.code == "permission_denied"


async def test_short_ok_status_is_io_error():
    from gavel.target.docker import DockerTarget
    t = DockerTarget.__new__(DockerTarget)

    async def fake_exec(argv, **kw):
        return ExecResult(0, Captured(b"ok\n", b"", 3), Captured(b"", b"", 0), False, 0.0)
    t.exec = fake_exec
    for call in (t.read_bytes("/x", max_bytes=1), t.write_bytes("/x", b"")):
        with pytest.raises(TargetError) as e:
            await call
        assert e.value.code == "io_error"

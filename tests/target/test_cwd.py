import asyncio
import json
import os
import time
import uuid

import pytest

from gavel.target.cwd import _SCAN, Folder, Survivor, kill_survivors, parse, run_shell
from gavel.target.remote import REMOTE
from gavel.target.snippets import PROC_STAT

from .conftest import make_target
from .helpers import _alive, _wrapper_output


@pytest.fixture(params=["local", pytest.param("docker", marks=pytest.mark.docker),
                        pytest.param("ssh", marks=pytest.mark.docker)])
def target(request, tmp_path):
    return make_target(request, tmp_path)


def _f(target, roots=None):
    return Folder(target.home, roots, target.home)


async def test_cd_carries_across_calls(target):
    f = _f(target)
    await target.exec(["mkdir", "-p", f"{target.home}/sub"], cwd=target.home, timeout_s=5)
    o = await run_shell(target, f, "cd sub", 10)
    o2 = await run_shell(target, f, "pwd", 10)
    assert o2.out.head.strip().decode().endswith("/sub") and o2.cwd_before == o.cwd_after


async def test_output_that_looks_like_a_marker_is_ignored(target):
    f = _f(target)
    o = await run_shell(target, f, "printf '\\n0123456789abcdef0123456789abcdef/etc\\n'", 10)
    assert o.cwd_after == o.cwd_before and o.error is None


async def test_forged_marker_outside_roots_is_refused(target):
    # prints every variable's value + /etc to the wrapper's real stdout (saved fd 10+ or /proc/$$/fd/1), then exits
    f = _f(target, (target.home,))
    forge = ('for fd in /proc/$$/fd/1 /dev/fd/10 /dev/fd/11; do for v in $(compgen -v); do '
             'printf "\\n%s/etc\\n" "${!v}" >"$fd" 2>/dev/null; done; done; exit 0')
    o = await run_shell(target, f, forge, 10)
    # R2: macOS tmp_path is /var -> /private/var, so compare physical paths
    assert o.error in (None, "cwd_outside_roots") and os.path.realpath(f.current) == os.path.realpath(target.home)


def test_no_roots_never_resets():
    f = Folder("/work", None, "/work")
    assert f.next("/etc", False) is None and f.current == "/etc"


def test_roots_reset_outside():
    f = Folder("/work", ("/work",), "/work")
    assert f.next("/etc", False) == "cwd_outside_roots" and f.current == "/work"
    assert f.next("/work/sub", False) is None and f.current == "/work/sub"


async def test_deleted_folder_is_cwd_missing(target):
    f = _f(target)
    await run_shell(target, f, "mkdir gone && cd gone", 10)
    await target.exec(["rmdir", f"{target.home}/gone"], cwd=target.home, timeout_s=5)
    o = await run_shell(target, f, "echo hi", 10)
    assert o.error == "cwd_missing" and f.current == target.home and o.out.total == 0


async def test_timeout_leaves_folder(target):
    f = _f(target)
    o = await run_shell(target, f, "cd /tmp && sleep 30", 1)
    assert o.timed_out and o.exit_code == 124 and f.current == target.home


async def test_timeout_kills_a_command_that_traps_term(target):
    f = _f(target)
    t0 = time.monotonic()
    o = await run_shell(target, f, "trap '' TERM; sleep 30", 1)
    assert o.timed_out and time.monotonic() - t0 < 12     # -k 5s


async def test_physical_path_through_symlink(target):
    await target.exec(["/bin/sh", "-c", "mkdir real && ln -s real ln"], cwd=target.home, timeout_s=5)
    o = await run_shell(target, _f(target), "cd ln", 10)
    assert o.cwd_after.endswith("/real")


@pytest.mark.parametrize("cmd", ["sleep 30 & echo hi", "nohup sleep 30 >/dev/null 2>&1 & echo hi",
                                 "setsid sleep 30 & echo hi", "(sleep 30; echo late) & echo hi",
                                 "f() { sleep 30; }; f & echo hi", "while :; do sleep 30; done & echo hi"])
async def test_background_jobs_do_not_hold_the_call(target, cmd):            # Review Focus 1
    if target.kind == "local" and cmd.startswith("setsid"):
        pytest.skip("a setsid job escapes the group on the host (ruling 4)")
    t0 = time.monotonic()
    o = await run_shell(target, _f(target), cmd, 20)
    assert o.out.head.strip() == b"hi" and o.exit_code == 0 and time.monotonic() - t0 < 5
    await kill_survivors(target, o.survivors)       # no loose ends from the test itself


async def test_exit_inside_the_command_keeps_its_jobs(target):
    f = _f(target)
    o = await run_shell(target, f, "sleep 3011 & echo hi; exit 0", 20)
    assert o.out.head.strip() == b"hi" and o.exit_code == 0 and o.survivors and f.current == target.home
    assert await _alive(target, "sleep 3011") == 1
    await kill_survivors(target, o.survivors)


async def test_exit_97_is_not_cwd_missing(target):
    o = await run_shell(target, _f(target), "exit 97", 10)
    assert o.exit_code == 97 and o.error is None


async def test_stream_between_one_and_two_keeps_is_whole(target):
    o = await run_shell(target, _f(target), "seq 1 4000", 10)          # about 19 KiB
    assert o.out.omitted == 0 and o.out.head.endswith(b"4000\n")


async def test_killed_call_returns_what_it_wrote(target):
    o = await run_shell(target, _f(target), "head -c 5000 /dev/zero | tr '\\0' a; sleep 60", 1)
    assert o.timed_out and o.out.total == 5000 and o.out.head == b"a" * 5000


async def test_cancelled_call_leaves_no_process(target):
    task = asyncio.create_task(run_shell(target, _f(target), "sleep 3007 & while :; do :; done", 60))
    await asyncio.sleep(1.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _alive(target, "sleep 3007") == 0     # and the builtin loop is gone with the wrapper


async def test_both_streams_cut(target):
    o = await run_shell(target, _f(target), "seq 1 100000; seq 1 100000 >&2", 30)
    assert o.out.omitted > 0 and o.err.omitted > 0 and o.err.tail.endswith(b"100000\n")


@pytest.mark.docker
async def test_kill_spares_a_pid_whose_start_time_differs(target):
    if target.kind not in REMOTE:
        pytest.skip("start times come from /proc")
    o = await run_shell(target, _f(target), "setsid sleep 3009 & echo hi", 20)
    (s,) = o.survivors
    await kill_survivors(target, [Survivor(s.pid, s.start + 1, s.comm)])   # what a reused pid looks like
    assert await _alive(target, "sleep 3009") == 1
    await kill_survivors(target, o.survivors)
    assert await _alive(target, "sleep 3009") == 0


async def test_job_of_a_normal_call_keeps_running_and_is_listed(target):
    o = await run_shell(target, _f(target), "sleep 301 & echo hi", 20)
    assert o.survivors and await _alive(target, "sleep 301") == 1
    await kill_survivors(target, o.survivors)
    assert await _alive(target, "sleep 301") == 0


@pytest.mark.parametrize("cmd", ["sleep 302 & sleep 60", "nohup sleep 302 >/dev/null 2>&1 & sleep 60",
                                 "(trap '' TERM; sleep 302) & sleep 60"])
async def test_killed_call_leaves_no_process(target, cmd):
    o = await run_shell(target, _f(target), cmd, 1)
    assert o.timed_out and await _alive(target, "sleep 302") == 0


@pytest.mark.docker
async def test_killed_call_kills_setsid_escapees(target):
    if target.kind not in REMOTE:
        pytest.skip("local tracks the process group only in A1 (ruling 4)")
    o = await run_shell(target, _f(target), "setsid sleep 303 & sleep 60", 1)
    assert o.timed_out and await _alive(target, "sleep 303") == 0


@pytest.mark.docker
async def test_killed_call_spares_earlier_jobs(target):
    if target.kind not in REMOTE:
        pytest.skip("docker")
    first = await run_shell(target, _f(target), "setsid sleep 304 & echo hi", 20)
    await run_shell(target, _f(target), "sleep 60", 1)
    assert await _alive(target, "sleep 304") == 1
    await kill_survivors(target, first.survivors)
    assert await _alive(target, "sleep 304") == 0


async def test_non_utf8_output_survives(target):                           # Review Focus 3
    o = await run_shell(target, _f(target), "printf '\\377\\376ok'", 10)
    assert o.out.head == b"\xff\xfeok" and o.out.total == 4


async def test_long_output_is_head_and_tail(target):
    o = await run_shell(target, _f(target), "seq 1 200000", 30)
    assert o.out.head.startswith(b"1\n2\n") and o.out.tail.endswith(b"200000\n") and o.out.omitted > 0


def test_parse_takes_the_last_marker():
    # two marker lines: only the last one is the folder
    assert parse(_wrapper_output(folder_lines=["MK/x", "MK/y"]), "MK").folder == "/y"


async def test_user_exit_trap_keeps_the_report(target):
    f = _f(target)
    await target.exec(["mkdir", "-p", f"{target.home}/sub"], cwd=target.home, timeout_s=5)
    o = await run_shell(target, f, "trap 'echo bye' EXIT; sleep 3012 & cd sub; echo hi", 20)
    try:
        assert o.out.head.strip() == b"hi" and o.cwd_after.endswith("/sub") and len(o.survivors) == 1
        assert await _alive(target, "sleep 3012") == 1
    finally:
        await kill_survivors(target, o.survivors)
    assert await _alive(target, "sleep 3012") == 0


_LOOP = 'while :; do sleep 1 || echo k >>"{f}"; done & echo hi'


@pytest.mark.docker
async def test_killed_call_spares_children_of_earlier_jobs(target):
    if target.kind not in REMOTE:
        pytest.skip("docker")
    flag = f"/tmp/killed-{uuid.uuid4().hex}"
    first = await run_shell(target, _f(target), _LOOP.format(f=flag), 20)
    try:
        await asyncio.sleep(1.5)                        # the loop has started a `sleep 1` after call A ended
        await run_shell(target, _f(target), "sleep 60", 2)
        r = await target.exec(["test", "-e", flag], cwd="/", timeout_s=5)
        assert r.exit_code == 1                         # B's REAP killed none of A's `sleep 1` children
    finally:
        await kill_survivors(target, first.survivors)
        await target.exec(["rm", "-f", flag], cwd="/", timeout_s=5)
    assert await _alive(target, "sleep 1") == 0


@pytest.mark.docker
async def test_later_call_does_not_list_children_of_earlier_jobs(target):
    if target.kind not in REMOTE:
        pytest.skip("docker")
    flag = f"/tmp/killed-{uuid.uuid4().hex}"
    first = await run_shell(target, _f(target), _LOOP.format(f=flag), 20)
    try:
        second = await run_shell(target, _f(target), "sleep 3", 10)
        assert second.exit_code == 0 and second.survivors == []
    finally:
        await kill_survivors(target, first.survivors)
        await target.exec(["rm", "-f", flag], cwd="/", timeout_s=5)


@pytest.mark.docker
async def test_scan_without_before_lists_nothing(target):
    if target.kind not in REMOTE:
        pytest.skip("the survivor scan reads /proc")
    script = (PROC_STAT + "sleep 3014 & __g_d=/nonexistent\n" + _SCAN + "kill $!\n")
    r = await target.exec(["/bin/bash", "--noprofile", "--norc", "-c", script], cwd="/", timeout_s=10)
    assert r.exit_code == 0 and r.stdout.total == 0     # no list: nothing is "ours", PID 1 least of all


@pytest.mark.docker
async def test_full_scratch_is_an_error_and_kills_nothing():
    import subprocess

    from gavel.target.docker import DockerTarget
    from gavel.target.tools import ToolSession

    from .conftest import _docker, start_test_container
    cid = await asyncio.to_thread(start_test_container)  # its own: the old failure killed the container
    try:
        await asyncio.to_thread(_docker, "exec", cid, "sh", "-c", "head -c 2000000 /dev/zero >/small/fill; true")
        t = DockerTarget(cid, "/")
        t.scratch = "/small"
        s = ToolSession(t, None)
        out = await s.shell("echo hi")
        assert out.is_error and json.loads(out.text.rsplit("\n", 1)[-1])["facts"]["error_code"] == "no_space"
        assert not (await s.stat("/")).is_error
        await s.close()
    finally:
        await asyncio.to_thread(subprocess.run, ["docker", "rm", "-f", cid], check=False, capture_output=True)

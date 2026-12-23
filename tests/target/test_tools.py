import asyncio
import json
import os
import re
import time

import pytest

from gavel.target.base import EDIT_MAX_BYTES
from gavel.target.local import LocalTarget
from gavel.target.tools import ToolSession

from .conftest import (
    StdioSession,
    _docker_target,
    _master_pid,
    close_ssh,
    laptop_server,
    new_ssh_target,
    open_ssh,
    sandbox_only,
)
from .helpers import _alive


def S(t):
    return ToolSession(t, None if t.kind == "docker" else (t.home,))


def facts(out):
    return json.loads(out.text.rsplit("\n", 1)[-1])["facts"]


@pytest.fixture(params=["local", pytest.param("docker", marks=pytest.mark.docker),
                        pytest.param("ssh", marks=pytest.mark.docker), pytest.param("laptop", marks=sandbox_only)])
async def session(request, tmp_path):
    """The shared suite on four targets; `laptop` is the real sandboxed server over stdio (ruling 8). Not run on
    laptop (in process only): test_roots_none_only_on_docker, test_facts_line_is_capped,
    test_roots_apply_on_docker_too."""
    if request.param == "laptop":
        s = await laptop_server(tmp_path, request.getfixturevalue("fake_home"))
    elif request.param == "docker":
        s = S(_docker_target(request.getfixturevalue("test_container"), None))
    elif request.param == "ssh":
        s = ToolSession(new_ssh_target(request.getfixturevalue("sshd_host")), None)
    else:
        home, scratch = tmp_path / "home", tmp_path / "scratch"
        home.mkdir()
        scratch.mkdir()
        s = S(LocalTarget(str(home), scratch=str(scratch), unsandboxed_for_tests=True))
    yield s
    await s.close()
    if request.param == "ssh":
        await close_ssh(s.target)


async def test_read_file_numbers_lines_and_pages(session):
    s = session
    await s.write_file("big.txt", "".join(f"line {i}\n" for i in range(1, 3001)))
    first = await s.read_file("big.txt")
    assert first.text.startswith("     1\tline 1\n") and "  2000\tline 2000" in first.text \
        and "line 2001" not in first.text
    rest = await s.read_file("big.txt", offset=2001)
    assert "  2001\tline 2001" in rest.text and "  3000\tline 3000" in rest.text


async def test_read_file_byte_cap_wins_over_limit(session):
    s = session
    await s.write_file("wide.txt", ("x" * 1000 + "\n") * 1000)          # ~1 MB, 1,000 lines
    out = await s.read_file("wide.txt")
    assert "[truncated at 256 KiB; continue with offset=" in out.text and len(out.text) < 300 * 1024


async def test_read_file_one_huge_line(session):
    s = session
    await s.write_file("one.txt", "y" * (300 * 1024))
    assert "[line 1 is longer than 256 KiB; first 256 KiB shown; continue with offset=2]" \
        in (await s.read_file("one.txt")).text


async def test_read_file_offset_past_end(session):
    s = session
    await s.write_file("s.txt", "a\nb\n")
    out = await s.read_file("s.txt", offset=10)
    assert not out.is_error and "[offset 10 is past the end: the file has 2 lines]" in out.text


async def test_read_file_refuses_binary(session):
    s, target = session, session.target
    await target.write_bytes(f"{target.home}/b.bin", b"\x00abc")
    out = await s.read_file("b.bin")
    assert out.is_error and "binary file (4 bytes): not shown" in out.text


async def test_read_file_bad_offset_is_bad_arg(session):
    s = session
    await s.write_file("s.txt", "a\n")
    for kw in ({"offset": 0}, {"limit": -1}, {"offset": "1"}, {"limit": True}):
        assert facts(await s.read_file("s.txt", **kw))["error_code"] == "bad_arg"


async def test_write_file_result_has_no_previous_content(session):
    s = session
    await s.write_file("a.txt", "secret-old")
    out = await s.write_file("a.txt", "two")
    assert "secret-old" not in out.text and "wrote 3 bytes" in out.text


async def test_edit_unique_absent_duplicate(session):
    s, target = session, session.target
    await s.write_file("e.txt", "a b a")
    assert "found 2 times" in (await s.edit_file("e.txt", "a", "x")).text
    assert "found 0 times" in (await s.edit_file("e.txt", "z", "x")).text
    assert not (await s.edit_file("e.txt", "b", "y")).is_error
    assert (await target.read_bytes(f"{target.home}/e.txt", max_bytes=10)).content == b"a y a"


async def test_edit_keeps_crlf_and_invalid_utf8(session):                     # Review Focus 4
    s, target = session, session.target
    await target.write_bytes(f"{target.home}/c.txt", b"\xffone\r\ntwo\r\nend")
    assert not (await s.edit_file("c.txt", "two", "three")).is_error
    assert (await target.read_bytes(f"{target.home}/c.txt", max_bytes=100)).content == b"\xffone\r\nthree\r\nend"


async def test_edit_refuses_empty_old_text(session):                          # Review Focus 5
    s, target = session, session.target
    await s.write_file("e.txt", "abc")
    for old in ("", "   ", "\n"):
        out = await s.edit_file("e.txt", old, "x")
        assert out.is_error and "old_text is empty" in out.text
    assert (await target.read_bytes(f"{target.home}/e.txt", max_bytes=10)).content == b"abc"


async def test_edit_refuses_files_over_10_mib(session):
    s, target = session, session.target
    await target.write_bytes(f"{target.home}/huge", b"a" * (EDIT_MAX_BYTES + 1))
    assert "file larger than 10 MiB" in (await s.edit_file("huge", "a", "b")).text


async def test_pwd_at_start_is_home_and_facts_carry_folders(session):
    s = session
    out = await s.shell("pwd")
    f = facts(out)
    assert out.text.startswith("exit 0") and f["cwd_before"] == f["cwd_after"]
    assert out.text.splitlines()[1] == f["cwd_after"]


async def test_shell_refuses_timeout_over_max(session):
    s = session
    out = await s.shell("true", timeout_s=1801)
    assert out.is_error and facts(out)["error_code"] == "bad_arg"


async def test_shell_long_output_marks_the_cut(session):
    s = session
    out = await s.shell("seq 1 200000")
    assert "bytes omitted ...]" in out.text and "200000" in out.text and len(out.text) < 40 * 1024


async def test_relative_paths_follow_cd(session):
    s, target = session, session.target
    await s.shell("mkdir d && cd d")
    await s.write_file("x", "1")
    assert facts(await s.stat(f"{target.home}/d/x"))["size"] == 1


async def test_list_dir_stat_disk_free(session):
    s = session
    await s.write_file("b.txt", "22")
    await s.write_file("a.txt", "1")
    await s.shell("mkdir c")
    lines = (await s.list_dir(".")).text.splitlines()[:-1]
    assert lines == ["f 1 a.txt", "f 2 b.txt", "d " + lines[2].split()[1] + " c"]
    st = facts(await s.stat("b.txt"))
    assert (st["type"], st["size"]) == ("file", 2) and re.fullmatch(r"[0-7]{3,4}", st["mode"])
    df = facts(await s.disk_free("."))
    assert df["total"] >= df["free"] > 0


async def test_stat_reports_a_symlink(session):
    s, target = session, session.target
    await target.exec(["ln", "-s", "nowhere", f"{target.home}/ln"], cwd=target.home, timeout_s=5)
    assert facts(await s.stat("ln"))["type"] == "symlink"


async def test_close_ends_every_job_of_the_session(session):
    s, target = session, session.target
    await s.shell("sleep 305 & echo a")
    await s.shell("sleep 305 & echo b")
    if isinstance(s, StdioSession):  # the laptop leg counts only the survivors its server reported
        assert len(target.pids) >= 2 and await _alive(target, "sleep 305") == 2
    await s.close()
    await s.close()  # safe twice
    assert await _alive(target, "sleep 305") == 0     # _alive from tests/target/helpers.py


async def test_edit_reports_broken_hardlink(session):
    s, target = session, session.target
    await s.write_file("h1", "x")
    await target.exec(["ln", f"{target.home}/h1", f"{target.home}/h2"], cwd=target.home, timeout_s=5)
    assert "hardlink" in facts(await s.edit_file("h1", "x", "y"))["metadata_dropped"]


async def test_roots_apply_on_docker_too(target):
    s = ToolSession(target, (target.home,))
    out = await s.shell("cd /")
    # R2: the local folder is physical (macOS /var -> /private/var); realpath of a container path is a no-op here
    assert facts(out)["error_code"] == "cwd_outside_roots" \
        and os.path.realpath(facts(out)["cwd_after"]) == os.path.realpath(target.home)


async def test_bad_utf8_argument_is_bad_arg(session):
    s = session
    if isinstance(s, StdioSession):  # named laptop exception: a lone surrogate cannot cross JSON-RPC; the SDK drops
        with pytest.raises(TimeoutError):  # the request unanswered, and the server keeps serving
            await asyncio.wait_for(s.edit_file("x", "\udcff", "y"), 3)
        assert "ok" in (await s.shell("echo ok")).text
        return
    out = await s.edit_file("x", "\udcff", "y")
    assert out.is_error and "not valid UTF-8" in out.text


def test_roots_none_only_on_docker(tmp_path):
    with pytest.raises(ValueError):
        ToolSession(LocalTarget(str(tmp_path), scratch=str(tmp_path), unsandboxed_for_tests=True), None)


def test_facts_line_is_capped():
    from gavel.target.tools import _out
    out = _out("x", False, survivors=list(range(100)), cwd_after="\u00e9" * 5000)
    f = facts(out)
    assert len(out.text.rsplit("\n", 1)[-1].encode()) <= 1024
    assert len(f["survivors"]) == 20 and f["survivors_more"] == 80 and f["cwd_after"].endswith("\u2026")


async def test_fifo_is_refused_fast_and_the_session_still_answers(session):
    s, target = session, session.target
    await target.exec(["mkfifo", f"{target.home}/p"], cwd=target.home, timeout_s=5)
    for call in (s.read_file("p"), s.edit_file("p", "a", "b")):
        out = await asyncio.wait_for(call, 5)
        assert out.is_error and "not a regular file" in out.text
    assert "ok" in (await asyncio.wait_for(s.shell("echo ok"), 10)).text


async def test_list_dir_escapes_newlines_in_names(session):
    s = session
    await s.write_file("a\nb", "1")
    await s.write_file("c\\d", "1")
    assert (await s.list_dir(".")).text.splitlines()[:-1] == ["f 1 a\\nb", "f 1 c\\\\d"]


async def test_nul_in_command_is_bad_arg(session):
    s = session
    out = await s.shell("echo a\0b")
    assert out.is_error and facts(out)["error_code"] == "bad_arg"


async def test_sudo_refused(session):
    s = session
    for cmd in ("sudo true", "echo x; sudo -n id"):
        out = await s.shell(cmd)
        assert out.is_error and facts(out)["error_code"] == "bad_arg" and "sudo is refused in M3" in out.text
    for cmd in ("echo pseudo", "echo sudoers"):
        assert not (await s.shell(cmd)).is_error


@pytest.mark.docker
async def test_close_on_ssh_kills_jobs_and_a_new_login_works(ssh_target, sshd_host):
    # the sweep's own exec succeeding implies it spared the session's master and login
    s = ToolSession(ssh_target, None)
    await s.shell("sleep 3013 & echo a")
    await s.close()  # kills every new process of the login user: no other SshTarget may be open now
    other = open_ssh(sshd_host, ssh_target.home)
    try:
        assert await _alive(other, "sleep 3013") == 0
    finally:
        await close_ssh(other)


@pytest.mark.docker
async def test_close_runs_ssh_exit(ssh_target, sshd_host):
    s = ToolSession(ssh_target, None)
    assert not (await s.shell("echo a")).is_error
    assert _master_pid(ssh_target.control_dir, str(sshd_host.config)) is not None
    await s.close()
    assert _master_pid(ssh_target.control_dir, str(sshd_host.config)) is None
    assert not os.path.lexists(f"{ssh_target.control_dir}/m")


async def test_shell_escapee_does_not_hold_ssh(session):
    s = session
    t0 = time.monotonic()
    # `>>`: on Linux `>` reopens the call's out file with O_TRUNC and can wipe `started`
    out = await s.shell("sleep 3094 >> /dev/stdout 2>&1 & echo started")  # the job's stdout is the call's
    assert not out.is_error and "started" in out.text and time.monotonic() - t0 < 5
    await s.close()
    assert await _alive(s.target, "sleep 3094") == 0


async def test_sigint_default_in_commands(session):
    out = await session.shell("sh -c 'kill -INT $$; echo survived'")
    assert "survived" not in out.text and facts(out)["exit_code"] == 130
    if not isinstance(session, StdioSession):  # and a raw exec (the laptop leg has no in-process target)
        r = await session.target.exec(["sh", "-c", "kill -INT $$; echo survived"], cwd="/", timeout_s=10)
        assert b"survived" not in r.stdout.head and r.exit_code in (130, -2)  # local reports the signal as -2

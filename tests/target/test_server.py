"""The gavel-target MCP server: in process over memory streams, plus the real process on docker."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.target.base import TargetGone
from gavel.target.local import LocalTarget
from gavel.target.server import TOOLS, build_server, init_options
from gavel.target.tools import ToolSession

from .conftest import _docker, start_test_container
from .helpers import _alive


@asynccontextmanager
async def _connect(session):
    server = build_server(session)
    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server), raise_exceptions=True))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


@pytest.fixture
async def session(tmp_path):
    target = LocalTarget(str(tmp_path), scratch=str(tmp_path / "scratch"), unsandboxed_for_tests=True)
    (tmp_path / "scratch").mkdir()
    s = ToolSession(target, (str(tmp_path),))
    yield s
    await s.close()


async def test_list_tools(session):
    async with _connect(session) as c:
        tools = (await c.list_tools()).tools
    assert tuple(t.name for t in tools) == TOOLS
    assert all(t.input_schema["additionalProperties"] is False for t in tools)
    assert [t.name for t in tools if t.annotations.read_only_hint] == ["read_file", "list_dir", "stat", "disk_free"]


async def test_write_read_roundtrip_text_only(session):
    async with _connect(session) as c:
        w = await c.call_tool("write_file", {"path": "a.txt", "content": "hello\n"})
        r = await c.call_tool("read_file", {"path": "a.txt"})
    assert not w.is_error and "hello" in r.content[0].text
    assert w.structured_content is None and r.structured_content is None


async def test_unknown_argument_refused(session):
    async with _connect(session) as c:
        r = await c.call_tool("read_file", {"path": "a.txt", "bogus": 1})
    assert r.is_error


@pytest.mark.parametrize("name, args", [("read_file", {"path": "a", "bogus": 1}), ("write_file", {"path": "a"}),
                                        ("nope", {})])
async def test_refusals_end_with_facts_line(session, name, args):
    async with _connect(session) as c:
        r = await c.call_tool(name, args)
    assert r.is_error and r.content[0].text.splitlines()[-1].startswith('{"facts": {')


async def test_tool_bug_is_an_error_result_and_serving_continues(session, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(session, "stat", boom)
    async with _connect(session) as c:
        r = await c.call_tool("stat", {"path": "."})
        assert r.is_error and r.content[0].text.startswith("error: io_error: internal error")
        assert "secret" not in r.content[0].text
        assert r.content[0].text.splitlines()[-1].startswith('{"facts": {')
        assert not (await c.call_tool("list_dir", {})).is_error


async def test_close_cancels_the_call_in_flight(tmp_path):
    target = LocalTarget(str(tmp_path), scratch=str(tmp_path / "scratch"), unsandboxed_for_tests=True)
    (tmp_path / "scratch").mkdir()
    s = ToolSession(target, (str(tmp_path),))
    call = asyncio.ensure_future(s.shell("sleep 3016"))
    for _ in range(50):
        if await _alive(target, "sleep 3016"):
            break
        await asyncio.sleep(0.1)
    assert await _alive(target, "sleep 3016") == 1
    await asyncio.wait_for(s.close(), 10)
    assert await _alive(target, "sleep 3016") == 0
    await asyncio.gather(call, return_exceptions=True)


async def test_session_end_kills_background_job(tmp_path):
    target = LocalTarget(str(tmp_path), scratch=str(tmp_path / "scratch"), unsandboxed_for_tests=True)
    (tmp_path / "scratch").mkdir()
    s = ToolSession(target, (str(tmp_path),))
    try:
        async with _connect(s) as c:
            await c.call_tool("shell", {"command": "sleep 3010 &"})
            assert await _alive(target, "sleep 3010") == 1
        await s.close()
        assert await _alive(target, "sleep 3010") == 0
    finally:
        await s.close()


async def test_target_gone_ends_the_run(session, monkeypatch):
    async def gone(*a, **k):
        raise TargetGone("container x is not running")

    monkeypatch.setattr(session, "stat", gone)
    with pytest.raises(BaseException) as ei:
        async with _connect(session) as c:
            await asyncio.wait_for(c.call_tool("stat", {"path": "."}), 10)
    assert "TargetGone" in repr(ei.value) or "TargetGone" in "".join(map(repr, getattr(ei.value, "exceptions", ())))


def test_cli_local_refuses_docker_arguments(tmp_path):
    r = subprocess.run([sys.executable, "-m", "gavel.target", "--kind", "local", "--home", str(tmp_path)],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 2 and "--kind local --root <path>" in r.stderr


def test_cli_other_kind_refused(tmp_path):
    r = subprocess.run([sys.executable, "-m", "gavel.target", "--kind", "ssh", "--home", str(tmp_path)],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 2


async def _docker_alive(cid, name):
    from gavel.target.docker import DockerTarget
    return await _alive(DockerTarget(cid, "/work"), name)


async def _wait_gone(cid, name):
    for _ in range(50):
        if await _docker_alive(cid, name) == 0:
            return True
        await asyncio.sleep(0.1)
    return False


async def _start(cid):
    """The real server process, initialised; returns (proc, call) where call(command) sends a shell call."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "gavel.target", "--kind", "docker", "--container", cid, "--home", "/work",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=None)
    n = 0

    async def send(m):
        proc.stdin.write((json.dumps(m) + "\n").encode())
        await proc.stdin.drain()

    async def call(command, wait=True):
        """Sends a shell call; with wait, returns the next line the server writes (its answer)."""
        nonlocal n
        n += 1
        await send({"jsonrpc": "2.0", "id": n, "method": "tools/call",
                    "params": {"name": "shell", "arguments": {"command": command}}})
        return await asyncio.wait_for(proc.stdout.readline(), 30) if wait else n

    call.send = send

    await send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
    await proc.stdout.readline()
    await send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return proc, call


@pytest.mark.docker
@pytest.mark.parametrize("how", ["stdin", "sigterm"])
async def test_docker_stdio_stop_kills_jobs(test_container, how):
    proc = None
    try:
        proc, call = await _start(test_container)
        assert b"hi" in await call("sleep 3014 & echo hi")
        assert await _docker_alive(test_container, "sleep 3014") == 1
        if how == "stdin":
            proc.stdin.close()
        else:
            proc.send_signal(signal.SIGTERM)
        await asyncio.wait_for(proc.wait(), 5)
        assert await _wait_gone(test_container, "sleep 3014")
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        await asyncio.to_thread(subprocess.run, ["docker", "exec", test_container, "pkill", "-f", "sleep 3014"],
                                check=False, capture_output=True)


@pytest.mark.docker
async def test_docker_target_gone_exits_nonzero():
    cid = await asyncio.to_thread(start_test_container)
    await asyncio.to_thread(_docker, "exec", cid, "mkdir", "-p", "/work")
    proc = None
    try:
        proc, call = await _start(cid)
        assert b'"isError":false' in await call("true")
        await asyncio.to_thread(_docker, "rm", "-f", cid)
        await call("true")
        assert await asyncio.wait_for(proc.wait(), 30) != 0
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        await asyncio.to_thread(subprocess.run, ["docker", "rm", "-f", cid], check=False, capture_output=True)


@pytest.mark.docker
async def test_docker_sigterm_during_a_call_kills_its_jobs(test_container):
    proc = None
    try:
        proc, call = await _start(test_container)
        task = asyncio.ensure_future(call("sleep 3015 & sleep 600"))
        await asyncio.sleep(1)
        assert await _docker_alive(test_container, "sleep 3015") == 1
        proc.send_signal(signal.SIGTERM)
        await asyncio.wait_for(proc.wait(), 10)
        assert await _wait_gone(test_container, "sleep 3015") and await _wait_gone(test_container, "sleep 600")
        task.cancel()
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        for n in ("sleep 3015", "sleep 600"):
            await asyncio.to_thread(subprocess.run, ["docker", "exec", test_container, "pkill", "-f", n],
                                    check=False, capture_output=True)


# --- Task 7: the server registered in Gavel ---------------------------------------------------------------------


def test_target_spec_is_writable():
    from gavel.tools.servers import target_spec
    spec = target_spec("docker", container_id="c1", home="/work/h", image_digest="sha256:ab")
    assert spec.read_only is False and spec.name == "gavel-target" and spec.impl == "target"
    assert spec.call_timeout_s == 1830 and spec.executable == sys.executable
    assert dict(spec.launch) == {"kind": "docker", "container": "c1", "image_digest": "sha256:ab", "home": "/work/h",
                                 "isolation": "no:inspect"}  # M3 C: no container c1, so not isolated (fail closed)


@pytest.mark.parametrize("change", [
    {"launch": (("kind", "local"),)},
    {"launch": (("kind", "docker"), ("image_digest", "sha256:ab"), ("home", "/work/h"))},
    {"launch": (("kind", "docker"), ("container", "c1"), ("image_digest", "sha256:ab"), ("home", ""))},
    {"argv": ("-m", "gavel.target", "--kind", "local", "--container", "c1", "--home", "/work/h")},
    {"executable": "/usr/bin/python3-other"},
    {"argv": ("-m", "gavel.target", "--kind", "docker", "--container", "other", "--home", "/work/h")},
    {"argv": ("-m", "gavel.target", "--kind", "docker", "--container", "c1", "--home", "/work/h", "--x")},
])
def test_other_target_specs_are_read_only(change):
    import dataclasses

    from gavel.tools.servers import target_spec
    spec = dataclasses.replace(target_spec("docker", container_id="c1", home="/work/h", image_digest="sha256:ab"),
                               **change)
    assert spec.read_only is True


@pytest.mark.parametrize("field", ["container_id", "home", "image_digest"])
def test_target_spec_refuses_empty_facts(field):
    from gavel.tools.servers import target_spec
    kw = {"container_id": "c1", "home": "/work/h", "image_digest": "sha256:ab", field: ""}
    with pytest.raises(ValueError):
        target_spec("docker", **kw)


async def test_malformed_target_spec_never_launches():
    import dataclasses

    from gavel.mcp.dispatch import ServerError, _streams
    from gavel.tools.servers import target_spec
    spec = dataclasses.replace(target_spec("docker", container_id="c1", home="/h", image_digest="sha256:ab"),
                               argv=("-c", "print(1)"))
    with pytest.raises(ServerError, match="impl 'target'"):
        async with _streams(spec):
            pass


def test_committed_pin_matches_the_server():
    from gavel.tools.pins import load_pins
    from gavel.tools.registry import pins_from_definitions

    from .helpers import listed_definitions
    defs = listed_definitions()
    assert [d.name for d in defs] == list(TOOLS)
    assert load_pins("gavel-target", "target") == pins_from_definitions(defs)



# --- final review fixes -----------------------------------------------------------------------------------------


async def _stop(proc, cid, *names):
    if proc is not None and proc.returncode is None:
        proc.kill()
        await proc.wait()
    for n in names:
        await asyncio.to_thread(subprocess.run, ["docker", "exec", cid, "pkill", "-f", n], check=False,
                                capture_output=True)


async def _until_alive(cid, name):
    for _ in range(50):
        if await _docker_alive(cid, name):
            return True
        await asyncio.sleep(0.1)
    return False


@pytest.mark.docker
async def test_docker_stdin_eof_mid_call_kills_the_call(test_container):
    names = ("sleep 3081", "sleep 3082", "sleep 600")
    proc = None
    try:
        proc, call = await _start(test_container)
        await call("setsid sleep 3081 & sleep 3082 & sleep 600", wait=False)
        assert all([await _until_alive(test_container, n) for n in names])
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 10)
        assert [n for n in names if not await _wait_gone(test_container, n)] == []
    finally:
        await _stop(proc, test_container, *names)


@pytest.mark.docker
async def test_docker_cancel_then_next_call_keeps_the_next_calls_job(test_container):
    names = ("sleep 3083", "sleep 3084", "sleep 601", "sleep 3085")
    proc = None
    try:
        proc, call = await _start(test_container)
        first = await call("setsid sleep 3083 & sleep 3084 & sleep 601", wait=False)
        assert await _until_alive(test_container, "sleep 601")
        await call.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": first}})
        second = await call("sleep 3085 & echo second", wait=False)
        while (m := json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))).get("id") != second:
            pass
        text = m["result"]["content"][0]["text"]
        f = json.loads(text.rsplit("\n", 1)[-1])["facts"]
        assert text.startswith("exit 0\nsecond") and f["exit_code"] == 0 and len(f["survivors"]) == 1
        await asyncio.sleep(3)  # an old REAP still running would claim it now
        assert await _docker_alive(test_container, "sleep 3085") == 1
        assert [n for n in names[:3] if not await _wait_gone(test_container, n)] == []
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 10)
        assert await _wait_gone(test_container, "sleep 3085")
    finally:
        await _stop(proc, test_container, *names)


@pytest.mark.docker
async def test_docker_job_forked_between_calls_dies_with_the_session(test_container):
    proc = None
    try:
        await asyncio.to_thread(_docker, "exec", "-d", test_container, "sleep", "3092")  # before the session
        assert await _until_alive(test_container, "sleep 3092")
        proc, call = await _start(test_container)
        assert b"hi" in await call("( sleep 2; setsid sleep 3087 & ) & echo hi")
        await asyncio.sleep(4)
        assert await _docker_alive(test_container, "sleep 3087") == 1
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 10)
        assert await _wait_gone(test_container, "sleep 3087")
        assert await _docker_alive(test_container, "sleep 3092") == 1
    finally:
        await _stop(proc, test_container, "sleep 3087", "sleep 3092")


@pytest.mark.docker
async def test_docker_sigterm_during_close_still_exits_zero(test_container):
    proc = None
    try:
        proc, call = await _start(test_container)
        assert b"hi" in await call("bash -c \"trap '' TERM; sleep 3086\" & echo hi")
        proc.stdin.close()
        await asyncio.sleep(0.5)  # close() is now waiting out the job's 2 s TERM grace
        proc.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(proc.wait(), 10) == 0
        assert await _wait_gone(test_container, "sleep 3086")
    finally:
        await _stop(proc, test_container, "sleep 3086")


# --- M3 A2 Task 5: the sandboxed local spec is the only writable, launchable local form ---------------------------

@pytest.fixture
def local_facts(tmp_path, fake_home, monkeypatch):
    from gavel.target.sandbox import profile_hash
    from gavel.tools import servers
    monkeypatch.setattr(servers, "real_home", lambda: str(fake_home))  # never the real home in these tests
    t = Path(os.path.realpath(tmp_path))
    (t / "root").mkdir()
    return {"root": str(t / "root"), "run_dir": str(t / "court" / "runs" / "R1"), "extra_roots": "",
            "host": "mac:0123456789abcdef", "os": "15.0", "profile_hash": profile_hash(), "undo": "snapshot",
            "snapshot": "R1/1"}


def test_local_spec_is_writable(local_facts):
    from gavel.tools.servers import target_spec
    spec = target_spec("local", **local_facts)
    assert spec.read_only is False and spec.executable == "/usr/bin/sandbox-exec" and spec.call_timeout_s == 1830
    assert spec.argv[0] == "-p" and spec.argv[2:6] == (sys.executable, "-m", "gavel.target", "--kind")
    assert dict(spec.launch) == {"kind": "local", **local_facts}
    assert [k for k, _ in spec.env] == ["PATH", "HOME", "LANG", "TMPDIR"]


def _bad_local(facts, fake_home, how):
    import dataclasses

    from gavel.tools.servers import target_spec
    spec = target_spec("local", **facts)
    launch = dict(spec.launch)
    if how == "missing_fact":
        return dataclasses.replace(spec, launch=tuple((k, v) for k, v in spec.launch if k != "os"))
    if how == "tenth_fact":
        return dataclasses.replace(spec, launch=(*spec.launch, ("extra", "x")))
    if how == "wrong_profile_hash":
        return dataclasses.replace(spec, launch=tuple({**launch, "profile_hash": "0" * 64}.items()))
    if how == "no_sandbox":
        return dataclasses.replace(spec, executable=sys.executable, argv=spec.argv[2:])
    if how == "edited_argv":
        return dataclasses.replace(spec, argv=(*spec.argv, "--extra-root", "/"))
    if how == "edited_profile":
        return dataclasses.replace(spec, argv=("-p", spec.argv[1].replace("(deny network*)", ""), *spec.argv[2:]))
    if how == "edited_env":
        return dataclasses.replace(spec, env=(*spec.env, ("PYTHONPATH", "/x")))
    if how == "root_is_home":
        return dataclasses.replace(spec, launch=tuple({**launch, "root": str(fake_home)}.items()))
    if how == "root_is_secret":
        return dataclasses.replace(spec, launch=tuple({**launch, "root": str(fake_home / ".ssh")}.items()))
    if how == "env_reset_flag":
        return dataclasses.replace(spec, argv=(*spec.argv, "--env-reset"))
    if how == "snapshot_without_id":
        return target_spec("local", **{**facts, "undo": "snapshot", "snapshot": ""})
    if how == "none_with_id":
        return target_spec("local", **{**facts, "undo": "none:too_large", "snapshot": "R1/1"})
    raise AssertionError(how)


BAD_LOCAL = ["missing_fact", "tenth_fact", "wrong_profile_hash", "no_sandbox", "edited_argv", "edited_profile",
             "edited_env", "root_is_home", "root_is_secret", "env_reset_flag", "snapshot_without_id", "none_with_id"]


@pytest.mark.parametrize("how", BAD_LOCAL)
def test_other_local_specs_are_read_only(local_facts, fake_home, how):
    assert _bad_local(local_facts, fake_home, how).read_only is True


@pytest.mark.parametrize("how", BAD_LOCAL)
async def test_other_local_specs_never_launch(local_facts, fake_home, how):
    from gavel.mcp.dispatch import ServerError, _streams
    with pytest.raises(ServerError, match="impl 'target'"):
        async with _streams(_bad_local(local_facts, fake_home, how)):
            pass


@pytest.mark.parametrize("rule, root", [("is_home_or_ancestor", "home"), ("secret", "home/.ssh")])
def test_local_spec_refuses_a_refused_root(local_facts, fake_home, rule, root):
    from gavel.target.roots import RootRefused
    from gavel.tools.servers import target_spec
    with pytest.raises(RootRefused) as e:
        target_spec("local", **{**local_facts, "root": str(fake_home.parent / root)})
    assert e.value.rule == rule


# --- final review: imports stay portable; the close sweep reports what it could not kill ---------------------------

def _py(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)


def test_servers_imports_without_pwd():  # Windows has no pwd module
    r = _py("import sys; sys.modules['pwd'] = None; import gavel.tools.servers")
    assert r.returncode == 0, r.stderr


def test_target_modules_import_without_libproc():  # --kind docker on Linux
    r = _py("""
import ctypes
class _NoSymbols:
    def __getattr__(self, name):
        raise AttributeError(name)
ctypes.CDLL = lambda *a, **k: _NoSymbols()
import gavel.target.procs as procs, gavel.target.local, gavel.target.cwd, gavel.target.snapshot, gavel.target.docker
try:
    procs.sandbox_peers()
except AttributeError:
    print("raised")
""")
    assert r.returncode == 0 and r.stdout.strip() == "raised", r.stderr


async def test_close_sweep_returns_the_peers_left(monkeypatch):
    from gavel.target import cwd, procs
    monkeypatch.setattr(procs, "sandbox_peers", lambda: [(999_999, 1)])
    monkeypatch.setattr(procs, "kill_peers", lambda peers, sig: None)
    assert await cwd.kill_every_peer(0.2) == 1
    monkeypatch.setattr(procs, "sandbox_peers", list)
    assert await cwd.kill_every_peer(0.2) == 0


# --- M3 B Task 4: the ssh spec and the --kind ssh server CLI -------------------------------------------------------

HOST_KEY = "SHA256:" + "A" * 43


def _ssh_cfg(tmp_path, extra: str = "", hostname: str = "127.0.0.1") -> Path:
    from .conftest import write_ssh_config
    cfg = write_ssh_config(tmp_path / "ssh_config", 2222, tmp_path / "key", tmp_path / "known_hosts")
    cfg.write_text(cfg.read_text().replace("HostName 127.0.0.1", f"HostName {hostname}") + extra)
    return cfg


def _ssh_spec(cfg, **kw):
    from gavel.tools.servers import target_spec
    return target_spec("ssh", **{"host": "gavel-test", "host_key": HOST_KEY, "home": "/home/gavel/w",
                                 "mode": "disposable", "control_dir": "/nonexistent/gt-x", "ssh_config": str(cfg),
                                 **kw})


@pytest.fixture
def ssh_g(monkeypatch):
    """Every subprocess.run of servers.py, recorded: the only one is `ssh -F <the spec's config> -G <host>`."""
    from gavel.tools import servers
    runs: list[list[str]] = []
    real = servers.subprocess.run

    def recording(argv, *a, **kw):
        runs.append(list(argv))
        return real(argv, *a, **kw)

    monkeypatch.setattr(servers.subprocess, "run", recording)
    return runs


def test_ssh_disposable_spec_is_writable(tmp_path, ssh_g):
    spec = _ssh_spec(_ssh_cfg(tmp_path))
    assert spec.read_only is False and spec.read_only is False and spec.impl == "target"  # twice: the cache
    assert ssh_g == [["/usr/bin/ssh", "-F", str(tmp_path / "ssh_config"), "-G", "gavel-test"]]  # cached per spec
    assert spec.executable == sys.executable and spec.call_timeout_s == 1830 and spec.env == (("PYTHONUTF8", "1"),)
    assert spec.launch == (("kind", "ssh"), ("host", "gavel-test"), ("host_key", HOST_KEY),
                           ("home", "/home/gavel/w"), ("mode", "disposable"), ("allowed_roots", ""), ("deny", ""))
    assert "/nonexistent/gt-x" in spec.argv and str(tmp_path / "ssh_config") in spec.argv  # argv only


def test_ssh_real_spec_launches_read_only(tmp_path, ssh_g):
    from gavel.tools.servers import target_launch_ok
    spec = _ssh_spec(_ssh_cfg(tmp_path), mode="real", allowed_roots=("/srv/a", "/srv/b"), deny="/home/gavel/w/x")
    assert target_launch_ok(spec) and spec.read_only is True
    assert dict(spec.launch)["allowed_roots"] == "/srv/a,/srv/b" and dict(spec.launch)["deny"] == "/home/gavel/w/x"
    assert spec.argv[-6:] == ("--allowed-root", "/srv/a", "--allowed-root", "/srv/b", "--deny", "/home/gavel/w/x")
    assert ssh_g == []  # a real spec runs no ssh -G


def test_ssh_spec_refuses_bad_inputs(tmp_path):
    cfg = _ssh_cfg(tmp_path)
    for kw in ({"allowed_roots": ("/srv/a,b",)}, {"mode": "disposable", "deny": "/x"}, {"ssh_config": ""},
               {"mode": "sometimes"}, {"host": "-oProxyCommand=x"}, {"control_dir": ""}):
        with pytest.raises(ValueError):
            _ssh_spec(cfg, **kw)


def _bad_ssh(tmp_path, how):
    import dataclasses
    if how in ("hostname", "proxycommand", "proxyjump"):
        extra = {"hostname": "", "proxycommand": "  ProxyCommand nc %h %p\n", "proxyjump": "  ProxyJump x\n"}[how]
        return _ssh_spec(_ssh_cfg(tmp_path, extra, "192.0.2.1" if how == "hostname" else "127.0.0.1"))
    spec = _ssh_spec(_ssh_cfg(tmp_path))
    launch = dict(spec.launch)
    if how == "missing_fact":
        return dataclasses.replace(spec, launch=tuple((k, v) for k, v in spec.launch if k != "deny"))
    if how == "extra_fact":
        return dataclasses.replace(spec, launch=(*spec.launch, ("port", "22")))
    if how == "host_key_not_sha256":
        key = "MD5:" + "a" * 32
        return dataclasses.replace(spec, launch=tuple({**launch, "host_key": key}.items()),
                                   argv=tuple(key if a == HOST_KEY else a for a in spec.argv))
    if how == "unknown_mode":
        return dataclasses.replace(spec, launch=tuple({**launch, "mode": "sometimes"}.items()),
                                   argv=tuple("sometimes" if a == "disposable" else a for a in spec.argv))
    if how == "edited_argv":
        return dataclasses.replace(spec, argv=(*spec.argv, "--allowed-root", "/"))
    if how == "no_ssh_config":
        i = spec.argv.index("--ssh-config")
        return dataclasses.replace(spec, argv=spec.argv[:i] + spec.argv[i + 2:])
    raise AssertionError(how)


BAD_SSH = ["missing_fact", "extra_fact", "host_key_not_sha256", "unknown_mode", "edited_argv", "no_ssh_config",
           "hostname", "proxycommand", "proxyjump"]


@pytest.mark.parametrize("how", BAD_SSH)
async def test_other_ssh_specs_are_read_only_and_never_launch(tmp_path, ssh_g, how):
    """Never connected: the only ssh any of them runs is `ssh -F <its config> -G` (which opens no connection)."""
    from gavel.mcp.dispatch import ServerError, _streams
    spec = _bad_ssh(tmp_path, how)
    assert spec.read_only is True
    with pytest.raises(ServerError, match="impl 'target'"):
        async with _streams(spec):
            pass
    assert all(r == ["/usr/bin/ssh", "-F", str(tmp_path / "ssh_config"), "-G", "gavel-test"] for r in ssh_g)


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "gavel.target", "--kind", "ssh", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120, check=False)


@pytest.mark.parametrize("kind, args, usage", [
    ("docker", ("--container", "c", "--home", "/work", "--ssh-config", "/c"), "--kind docker --container"),
    ("local", ("--root", "/r", "--scratch", "/s", "--snap", "/n", "--host", "mac:x", "--mode", "real"),
     "--kind local --root"),
])
def test_cli_other_kinds_refuse_ssh_flags(kind, args, usage):
    r = subprocess.run([sys.executable, "-m", "gavel.target", "--kind", kind, *args], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 2 and usage in r.stderr, r.stderr


@pytest.mark.parametrize("args", [
    (),
    ("--host", "gavel-test", "--host-key", HOST_KEY, "--control-dir", "/x", "--mode", "disposable"),  # no config
    ("--host", "gavel-test", "--host-key", HOST_KEY, "--control-dir", "/x", "--mode", "disposable",
     "--ssh-config", "/c", "--allowed-root", "/srv"),
    ("--host", "gavel-test", "--host-key", HOST_KEY, "--control-dir", "/x", "--mode", "disposable",
     "--ssh-config", "/c", "--deny", "/srv"),
    ("--host", "gavel-test", "--host-key", HOST_KEY, "--control-dir", "/x", "--mode", "other"),
    ("--host", "gavel-test", "--control-dir", "/x", "--mode", "real"),  # no host key
    ("--host", "gavel-test", "--host-key", HOST_KEY, "--control-dir", "/x", "--mode", "real", "--container", "c"),
])
def test_cli_ssh_usage(args):
    r = _cli(*args)
    assert r.returncode == 2 and "--kind ssh --host <alias> --host-key <SHA256:" in r.stderr, r.stderr


def _host_key(host) -> str:
    out = subprocess.run(["/usr/bin/ssh-keygen", "-l", "-f", str(host.config.parent / "host_key.pub")],
                         capture_output=True, text=True, check=True).stdout
    return out.split()[1]


@pytest.mark.docker
@pytest.mark.parametrize("extra, message", [
    (("--host-key", HOST_KEY, "--mode", "disposable"), "host key does not match the launch fact"),
    (("--mode", "real", "--deny", "nope"), "not found on the host: nope"),  # a ToolSession start-up refusal
])
def test_cli_ssh_startup_failure_exits_1_and_ends_the_master(sshd_host, extra, message):
    from .conftest import _master_pid, control_dir
    cfg = str(sshd_host.config)
    d = control_dir(sshd_host.config)
    key = () if "--host-key" in extra else ("--host-key", _host_key(sshd_host))
    r = _cli("--host", "gavel-test", "--control-dir", d, "--home", "/home/gavel", "--ssh-config", cfg, *key, *extra)
    assert r.returncode == 1 and r.stderr.strip() == f"gavel-target: {message}", r.stderr
    assert _master_pid(d, cfg) is None and not os.path.lexists(f"{d}/m")

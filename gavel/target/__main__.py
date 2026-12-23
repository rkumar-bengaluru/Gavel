"""python -m gavel.target: serve the gavel-target MCP server over stdio, for one docker container or, inside the
laptop sandbox, for this machine (`--kind local`, M3 A2), or for one host over ssh (`--kind ssh`, M3 B)."""

from __future__ import annotations

import argparse
import asyncio
import errno
import os
import secrets
import signal
import sys

import anyio
from mcp.server.stdio import stdio_server

from gavel.target.base import TargetGone
from gavel.target.docker import DockerTarget
from gavel.target.local import LocalTarget
from gavel.target.sandbox import in_sandbox
from gavel.target.server import build_server, init_options
from gavel.target.ssh import SshTarget
from gavel.target.tools import ToolSession


def _die(exc: BaseException) -> None:
    # the target is unreachable: exit non-zero at once (the stdin reader thread would hang a normal exit)
    print("gavel-target: " + " ".join(str(exc).split()), file=sys.stderr, flush=True)
    os._exit(1)


def _refuse(why: str) -> None:
    print(why, file=sys.stderr, flush=True)
    sys.exit(2)


def _probe_snap(snap: str) -> None:
    """The snapshot folder must be refused by the OS: a probe file written anyway is removed before exiting."""
    path = os.path.join(snap, f".gavel-probe-{secrets.token_hex(8)}")
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError as e:
        if e.errno == errno.EPERM:
            return
        _refuse(f"sandbox probe write failed without EPERM: {errno.errorcode.get(e.errno, e.errno)}")
    try:
        os.unlink(path)
    finally:
        _refuse("sandbox probe write succeeded")


def _local_session(a: argparse.Namespace) -> ToolSession:
    keep = ("PATH", "HOME", "LANG", "TMPDIR")  # the SDK merges LOGNAME, SHELL, TERM, USER under the spec's env
    extra = [n for n in os.environ if n not in keep]
    if a.env_reset and extra:  # the flag only stops a second re-exec; it never skips the reset
        _refuse("environment not reset")
    for name in extra:
        del os.environ[name]
    if not in_sandbox():
        _refuse("local needs the sandbox")
    if extra:  # re-exec once (the sandbox carries over): the exec-time environment the OS keeps (KERN_PROCARGS2)
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:], "--env-reset"], dict(os.environ))  # 4 names
    _probe_snap(a.snap)
    roots = (a.root, *a.extra_root)
    try:  # R16: the profile grants scratch writes, so the in-process check does too; cd stays in the roots
        target = LocalTarget(a.root, scratch=a.scratch, sandboxed=True, write_roots=(a.root, a.scratch, *a.extra_root),
                             host=a.host)
    except RuntimeError as exc:
        _refuse(str(exc))
    return ToolSession(target, roots)


SSH_USAGE = ("--kind ssh --host <alias> --host-key <SHA256:...> --control-dir <path> --mode disposable|real "
             "[--home <path>] [--ssh-config <path>] [--allowed-root <path> ...] [--deny <path> ...] is required; "
             "--allowed-root and --deny only with real, --ssh-config with disposable")


def _ssh_session(a: argparse.Namespace) -> ToolSession:
    try:
        target = SshTarget(a.host, a.home, control_dir=a.control_dir, ssh_config=a.ssh_config,
                           disposable=a.mode == "disposable")
    except (TargetGone, ValueError) as exc:  # SshTarget ends its own master on a refused start-up
        _die(exc)
    try:  # from here the master is ours: every start-up failure ends it before exiting
        if target.identity["host_key"] != a.host_key:  # a re-pointed alias never acts under the old identity
            raise TargetGone("host key does not match the launch fact")
        return ToolSession(target, None, real=a.mode == "real", allowed_roots=tuple(a.allowed_root),
                           deny=tuple(a.deny))
    except BaseException as exc:  # noqa: BLE001 - any start-up failure: end the master, then exit 1
        asyncio.run(target.close())
        _die(exc)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m gavel.target", description=__doc__)
    p.add_argument("--kind", required=True)
    p.add_argument("--container")  # docker
    p.add_argument("--home")  # docker, ssh
    for name in ("--host-key", "--control-dir", "--mode", "--ssh-config"):  # ssh (--host too)
        p.add_argument(name)
    p.add_argument("--allowed-root", action="append", default=[])  # ssh real
    p.add_argument("--deny", action="append", default=[])  # ssh real
    for name in ("--root", "--scratch", "--snap", "--host"):  # local
        p.add_argument(name)
    p.add_argument("--extra-root", action="append", default=[])  # local
    p.add_argument("--env-reset", action="store_true")  # local: set by the CLI's own re-exec only
    p.add_argument("--keep-services", action="store_true")  # docker: jobs outlive the session (M3 D, Harbor)
    a = p.parse_args(argv)
    ssh_only = (a.host_key, a.control_dir, a.mode, a.ssh_config, a.allowed_root, a.deny)
    if a.keep_services and a.kind != "docker":
        _refuse("--keep-services is for --kind docker only")
    if a.kind == "local":
        if not all((a.root, a.scratch, a.snap, a.host)) or a.home or a.container or any(ssh_only):
            _refuse("--kind local --root <path> --scratch <path> --snap <path> --host <fact> is required")
        session = _local_session(a)
    elif a.kind == "ssh":
        if not all((a.host, a.host_key, a.control_dir)) or a.mode not in ("disposable", "real") \
                or a.container or a.root or a.scratch or a.snap or a.extra_root or a.env_reset \
                or (a.mode == "disposable" and (a.allowed_root or a.deny or not a.ssh_config)):
            _refuse(SSH_USAGE)
        session = _ssh_session(a)
    elif a.kind != "docker" or not a.container or not a.home or a.root or a.scratch or a.snap or a.host \
            or a.extra_root or a.env_reset or any(ssh_only):
        _refuse("--kind docker --container <id> --home <path> is required")
    else:
        try:
            session = ToolSession(DockerTarget(a.container, a.home), None, keep_services=a.keep_services)
        except TargetGone as exc:
            _die(exc)
    server = build_server(session, on_gone=_die)

    async def serve() -> None:
        try:
            async with anyio.create_task_group() as tg:
                async def on_term() -> None:
                    # SIGTERM is a normal stop: kill the jobs, then leave at once (the stdin reader thread
                    # cannot be cancelled, so a normal unwind would hang on it)
                    with anyio.open_signal_receiver(signal.SIGTERM) as sigs:
                        async for _ in sigs:
                            await session.close()
                            os._exit(0)

                tg.start_soon(on_term)
                async with stdio_server() as (read, write):
                    # raise_exceptions: a TargetGone (or any fault) ends the run and the process exits non-zero
                    await server.run(read, write, init_options(server), raise_exceptions=True)
                tg.cancel_scope.cancel()
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a client's TERM after closing stdin must not cut close()
            with anyio.CancelScope(shield=True):
                await session.close()

    anyio.run(serve)


if __name__ == "__main__":
    main()

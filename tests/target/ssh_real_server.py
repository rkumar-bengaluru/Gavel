"""Test only: serves a real-mode ToolSession on the test sshd over stdio. Launched by tests/target/test_ssh.py;
nothing under gavel/ uses it. Arguments: <ssh config> <control dir> <home> [--allow <root>]... [--deny <path>]...
Like the suite's session guard, it refuses any ssh without -F before it runs."""

import argparse
import os
import subprocess

import anyio
from mcp.server.stdio import stdio_server

from gavel.target.server import build_server, init_options
from gavel.target.ssh import SshTarget
from gavel.target.tools import ToolSession

_real = subprocess.Popen


class _Guarded(_real):
    def __init__(self, args, *a, **kw):
        if os.path.basename(str(args[0])) == "ssh" and "-F" not in [str(x) for x in args]:
            raise AssertionError(f"refused, would use the owner's own ssh setup: {args}")
        super().__init__(args, *a, **kw)


subprocess.Popen = _Guarded

p = argparse.ArgumentParser()
p.add_argument("config")
p.add_argument("control_dir")
p.add_argument("home")
p.add_argument("--allow", action="append", default=[])
p.add_argument("--deny", action="append", default=[])
a = p.parse_args()
session = ToolSession(SshTarget("gavel-test", a.home, control_dir=a.control_dir, ssh_config=a.config), None,
                      real=True, allowed_roots=tuple(a.allow), deny=tuple(a.deny))
server = build_server(session)


async def serve() -> None:
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, init_options(server))
    finally:
        await session.close()


anyio.run(serve)
os._exit(0)  # the stdin reader thread must not hold the exit

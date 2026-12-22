"""Test helpers shared by test_cwd.py and test_tools.py, and the gavel-target pin (Task 7)."""

import asyncio
import tempfile
from pathlib import Path

from gavel.target.remote import REMOTE

_LIST = 'cd /proc && for p in [0-9]*; do cat "$p/cmdline" 2>/dev/null; echo; done'


async def _alive(target, name: str) -> int:
    """How many processes have exactly `name` as their command line (docker and ssh by /proc, local by ps)."""
    pids = getattr(target, "pids", None)
    if pids is not None:  # the laptop leg (ruling 8): only the processes its server reported, listed host-side
        if not pids:
            return 0
        r = await target.exec(["/bin/ps", "-o", "command=", "-p", ",".join(map(str, pids))], cwd="/", timeout_s=10)
        return [line.strip() for line in r.stdout.head.split(b"\n")].count(name.encode())
    if target.kind in REMOTE:
        r = await target.exec(["/bin/sh", "-c", _LIST], cwd="/", timeout_s=10, keep_bytes=4 * 1024 * 1024)
        lines = [line.rstrip(b"\0").replace(b"\0", b" ") for line in r.stdout.head.split(b"\n")]
    else:
        r = await target.exec(["ps", "-A", "-o", "command="], cwd="/", timeout_s=10, keep_bytes=4 * 1024 * 1024)
        lines = [line.strip() for line in r.stdout.head.split(b"\n")]
    return lines.count(name.encode())


def _wrapper_output(*, out: bytes = b"", err: bytes = b"", survivors: list[str] = (), folder_lines: list[str] = (),
                    done: int | None = 0) -> bytes:
    """A well-formed wrapper answer: streams with sizes, survivor lines, folder lines, then `done`."""
    text = b"out %d\n%s" % (len(out), out) + b"err %d\n%s" % (len(err), err)
    text += b"".join(b"s %s\n" % s.encode() for s in survivors)
    text += b"".join(b"\n" + f.encode() for f in folder_lines)
    return text + (b"\ndone %d\n" % done if done is not None else b"")


def listed_definitions():
    """The in-process gavel-target server's tools/list as ToolDefinitions, converted as `gavel tools pin` does."""
    from gavel.intercept.pipeline import Pipeline
    from gavel.target.local import LocalTarget
    from gavel.target.server import build_server
    from gavel.target.tools import ToolSession
    from gavel.tools.servers import TARGET_SERVER_NAME, ServerSpec

    async def listed(home: str):
        session = ToolSession(LocalTarget(home, scratch=home, unsandboxed_for_tests=True), (home,))
        spec = ServerSpec(name=TARGET_SERVER_NAME, impl="test", executable="", argv=(), package="gavel.target",
                          commit=None, launch=(), inproc=build_server(session))
        try:
            return list(await Pipeline.list_definitions(spec))
        finally:
            await session.close()

    with tempfile.TemporaryDirectory() as home:
        return asyncio.run(listed(home))


def repin() -> Path:
    """Rewrite gavel/pins/gavel-target.target.json from the in-process listing (reviewed as a diff)."""
    from gavel.tools.pins import write_pins
    return write_pins("gavel-target", "target", listed_definitions())

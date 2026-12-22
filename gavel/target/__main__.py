"""python -m gavel.target: serve the gavel-target MCP server over stdio for one docker container."""

from __future__ import annotations

import argparse
import os
import signal
import sys

import anyio
from mcp.server.stdio import stdio_server

from gavel.target.base import TargetGone
from gavel.target.docker import DockerTarget
from gavel.target.server import build_server, init_options
from gavel.target.tools import ToolSession


def _die(exc: BaseException) -> None:
    # the target is unreachable: exit non-zero at once (the stdin reader thread would hang a normal exit)
    print("gavel-target: " + " ".join(str(exc).split()), file=sys.stderr, flush=True)
    os._exit(1)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m gavel.target", description=__doc__)
    p.add_argument("--kind", required=True)
    p.add_argument("--container")
    p.add_argument("--home", required=True)
    a = p.parse_args(argv)
    if a.kind == "local":
        print("local needs the sandbox: part A2", file=sys.stderr)
        sys.exit(2)
    if a.kind != "docker" or not a.container:
        print("--kind docker --container <id> is required", file=sys.stderr)
        sys.exit(2)
    try:
        session = ToolSession(DockerTarget(a.container, a.home), None)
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

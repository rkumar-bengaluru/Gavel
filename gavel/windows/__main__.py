"""python -m gavel.windows: serve the gavel-probes MCP server (M4a C4) over stdio. Launched only by
gavel/mcp/dispatch.py, from gavel.tools.servers.probes_spec."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import anyio
from mcp.server.stdio import stdio_server

from gavel.windows.server import build_server, init_options


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m gavel.windows", description=__doc__)
    p.add_argument("--shell", choices=("powershell", "pwsh"), required=True)
    p.add_argument("--pwsh-path", default=None, help="absolute path to pwsh, resolved by the parent (required for pwsh)")
    return p


def main(argv: list[str] | None = None) -> None:
    parser = _parser()
    a = parser.parse_args(argv)
    if a.shell == "pwsh" and not (a.pwsh_path and Path(a.pwsh_path).is_absolute()):
        parser.error("--shell pwsh needs an absolute --pwsh-path")
    if a.shell == "powershell" and a.pwsh_path is not None:
        parser.error("--pwsh-path is only for --shell pwsh")
    server = build_server(a.shell, a.pwsh_path)

    async def serve() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, init_options(server))

    anyio.run(serve)


if __name__ == "__main__":
    sys.exit(main())

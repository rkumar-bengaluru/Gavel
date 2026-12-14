"""The gavel-probes MCP server (M4a C4): the real probes of design 5.3 as hidden harness-read tools.

One tool `probe_<name>` per `PROBES` entry, plus `probe_host_info` (read at startup). Each tool's arguments are
strings, as its ProbeSpec declares them; its result is the probe's checked value as compact JSON text, and a
`WindowsProbeError` is an `isError` result `"<fault>: <detail>"`. The blocking runner runs in a worker thread,
so one slow probe never stalls the session. Only gavel/mcp/dispatch.py launches this server, and only
Dispatcher.harness_read calls it: every tool here only reads.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any

import anyio.to_thread
from mcp.server import InitializationOptions, NotificationOptions, Server, ServerRequestContext
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)

from gavel.windows.probes import PROBES, WindowsProbeError, run_host_info, run_probe
from gavel.windows.ps import Shell

SERVER_NAME = "gavel-probes"
SERVER_VERSION = "m4a"
PREFIX = "probe_"
HOST_INFO_TOOL = "probe_host_info"
_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _schema(args: dict[str, str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {k: {"type": "string", "pattern": p} for k, p in args.items()},
        "required": sorted(args),
        "additionalProperties": False,
    }


def tools() -> list[Tool]:
    """What tools/list serves: the probes in PROBES order, then the host facts."""
    out = [
        Tool(name=f"{PREFIX}{name}", description=f"Gavel probe {name} (design 5.3): runs a fixed read-only "
             "PowerShell script and returns its checked JSON value. Harness-only.",
             input_schema=_schema(dict(spec.args)), annotations=_READ_ONLY)
        for name, spec in PROBES.items()
    ]
    out.append(Tool(name=HOST_INFO_TOOL, description="Gavel host facts: the PowerShell version and edition, the "
                    "OS build number and whether the token is elevated, read at startup. Harness-only.",
                    input_schema=_schema({}),
                    annotations=_READ_ONLY))
    return out


def _text(text: str, *, error: bool = False) -> CallToolResult:
    content = [TextContent(type="text", text=text)]
    return CallToolResult(content=content, is_error=True) if error else CallToolResult(content=content)


def build_server(
    shell: Shell,
    pwsh_path: str | None = None,
    *,
    probe: Callable[..., Any] = run_probe,
    host_info: Callable[..., Any] = run_host_info,
) -> Server:
    """The server for one shell; `probe` and `host_info` stand in for the runner in tests."""
    listed = ListToolsResult(tools=tools())

    async def on_list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return listed

    async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        name, args = params.name, dict(params.arguments or {})
        if name == HOST_INFO_TOOL:
            if args:
                return _text(f"bad_arg: {HOST_INFO_TOOL} takes no arguments", error=True)
            call = functools.partial(host_info, shell=shell, pwsh_path=pwsh_path)
        elif name.startswith(PREFIX) and name[len(PREFIX):] in PROBES:
            call = functools.partial(probe, name[len(PREFIX):], args, shell=shell, pwsh_path=pwsh_path)
        else:
            return _text(f"bad_arg: no such probe tool: {name!r}", error=True)
        try:
            value = await anyio.to_thread.run_sync(call)
        except WindowsProbeError as exc:
            return _text(f"{exc.fault}: {exc.detail}", error=True)
        return _text(json.dumps(value, ensure_ascii=False, separators=(",", ":")))

    return Server(SERVER_NAME, version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def init_options(server: Server) -> InitializationOptions:
    return server.create_initialization_options(NotificationOptions())

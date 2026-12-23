"""The gavel-target MCP server (M3 A1): the seven tools of ToolSession over MCP, text-only results.

Tool definitions do not depend on the target, so the pin is the same for every container. A TargetGone from any
tool goes to on_gone (__main__ exits the process non-zero, so Gavel records `server_exited`); without
on_gone it propagates out of the handler.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable
from typing import Any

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

from gavel.target.base import TargetError, TargetGone
from gavel.target.tools import REAL_TOOLS, ToolOutput, ToolSession, error_output

SERVER_NAME = "gavel-target"
SERVER_VERSION = "m3a1"
TOOLS = ("read_file", "write_file", "edit_file", "shell", "list_dir", "stat", "disk_free")
_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
_STR, _INT, _NUM = {"type": "string"}, {"type": "integer", "minimum": 1}, {"type": "number"}


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


# name -> (description, properties, required, read only)
_SPECS: dict[str, tuple[str, dict[str, Any], list[str], bool]] = {
    "read_file": ("Read a text file, numbered lines from `offset` (1-based), at most `limit` lines.",
                  {"path": _STR, "offset": _INT, "limit": _INT}, ["path"], True),
    "write_file": ("Write a whole file atomically (creates or replaces it).",
                   {"path": _STR, "content": _STR}, ["path", "content"], False),
    "edit_file": ("Replace one exact occurrence of old_text with new_text in a file.",
                  {"path": _STR, "old_text": _STR, "new_text": _STR}, ["path", "old_text", "new_text"], False),
    "shell": ("Run a command with /bin/bash -c; the current folder carries over between calls.",
              {"command": _STR, "timeout_s": _NUM}, ["command"], False),
    "list_dir": ("List a folder.", {"path": _STR}, [], True),
    "stat": ("Type, size, mode and times of a path.", {"path": _STR}, ["path"], True),
    "disk_free": ("Free space of the filesystem holding a path.", {"path": _STR}, [], True),
}
assert tuple(_SPECS) == TOOLS


def tools(names: tuple[str, ...] = TOOLS) -> list[Tool]:
    return [Tool(name=n, description=d, input_schema=_schema(p, r), annotations=_READ_ONLY if ro else _WRITE)
            for n, (d, p, r, ro) in _SPECS.items() if n in names]


def build_server(session: ToolSession, on_gone: Callable[[TargetGone], None] | None = None) -> Server:
    """A real-mode session lists (and serves) REAL_TOOLS only; any other name gets the schema error."""
    names = REAL_TOOLS if session.real else TOOLS
    listed = ListToolsResult(tools=tools(names))

    async def on_list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return listed

    async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        spec = _SPECS.get(params.name) if params.name in names else None
        args = params.arguments or {}
        out: ToolOutput
        if spec is None or not set(args) <= set(spec[1]) or not set(spec[2]) <= set(args):
            out = error_output(TargetError("bad_arg", f"arguments do not match the schema of {params.name!r}"))
        else:
            try:
                out = await getattr(session, params.name)(**args)
            except TargetGone as exc:
                if on_gone is not None:
                    on_gone(exc)
                raise
            except Exception:  # noqa: BLE001 - a bug in a tool: log it, answer the call, keep serving; no exception text to the model
                traceback.print_exc(file=sys.stderr)
                out = error_output(TargetError("io_error", "internal error"))
        return CallToolResult(content=[TextContent(type="text", text=out.text)], is_error=out.is_error)

    return Server(SERVER_NAME, version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def init_options(server: Server) -> InitializationOptions:
    return server.create_initialization_options(NotificationOptions())

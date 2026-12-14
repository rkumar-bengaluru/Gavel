"""python -m gavel.windows.actions --shell powershell|pwsh [--pwsh-path P] [--list-only]: the gavel-actions server.

The harness actions of M4b-1 D12, the first Gavel-owned scripts that CHANGE a machine. One tool per action,
`action_<name>`, each running one fixed script in gavel/windows/action_scripts through the PowerShell runner
(gavel/windows/ps.py: parameters ride base64 JSON, never interpolated, M4a C6). Today the one action is
`action_task_restore_xml {xml, path, name}`: Register-ScheduledTask from the snapshot's exported XML, never forced.

Defence in depth, because this server must never change the laptop (F11):
- `actions` is a read-only impl (gavel/tools/servers.py), so a configuration with this server is read-only host
  mode, which refuses every one of its tools before dispatch;
- `--list-only` serves the tool list with handlers that refuse every call; it runs no script. It is the only mode
  `gavel tools pin --impl actions` launches;
- without `--list-only`, build_server refuses to start unless the guest marker exists (GUEST_MARKER, written by
  M4b-2's golden image; it never exists on the laptop), whatever the runner;
- arguments are checked against the input schema's patterns (the probes' PATH and TASK) before the runner, so a
  malformed path never reaches PowerShell (F24); path and name also refuse control characters and '.'/'..'
  segments, and the XML must parse without a DTD and any RegistrationInfo/URI must be exactly path+name.
`runner` has no default: main() alone passes ps.run, tests always pass a fake and a tmp_path marker; static
tests hold both. Only gavel/mcp/dispatch.py
launches this server, and only a rollback ticket for the exact harness action key reaches it (gavel/mcp/checks.py).
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
import xml.etree.ElementTree as ET  # DTDs are refused before parsing
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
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

from gavel.windows.probes import PATH, TASK
from gavel.windows.ps import ACTION_SCRIPTS_ROOT, PsResult, Shell, run

SERVER_NAME = "gavel-actions"
SERVER_VERSION = "m4b1"
PREFIX = "action_"
GUEST_MARKER = Path("C:\\gavel\\wam\\.gavel-pin.json")  # the golden image's pin record (M4b-2); never on the laptop
# D10's parse cap, in UTF-8 bytes; the command-line limit (F9) is the tighter one in practice. Duplicated on purpose
# from gavel/change/rows.py::XML_CAP (gavel.windows imports nothing from gavel.change: import contract 3): keep equal.
XML_CAP = 256 * 1024
TIMEOUT_S = 60.0
_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
# action -> (description, {argument: JSON schema}); a "pattern" is matched with re.fullmatch(..., re.ASCII).
ACTIONS: dict[str, tuple[str, dict[str, dict[str, Any]]]] = {
    "task_restore_xml": (
        ("Gavel harness action: register a scheduled task again from the XML its snapshot exported "
         "(Register-ScheduledTask -Xml, never forced; stored credentials are not restored). Harness-only."),
        {"xml": {"type": "string", "minLength": 1, "maxLength": XML_CAP},
         "path": {"type": "string", "pattern": PATH},
         "name": {"type": "string", "pattern": TASK}},
    ),
}
LIST_ONLY_REFUSAL = "refused: list_only: this gavel-actions server lists its tools and runs nothing"


class ActionsRefused(Exception):
    """The server will not start its real runner here (no guest marker)."""


def _schema(args: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {"type": "object", "properties": args, "required": sorted(args), "additionalProperties": False}


def tools() -> list[Tool]:
    """What tools/list serves: one hidden write tool per action."""
    return [Tool(name=f"{PREFIX}{name}", description=desc, input_schema=_schema(args), annotations=_WRITE)
            for name, (desc, args) in ACTIONS.items()]


def check_args(action: str, args: Any) -> dict[str, str] | str:
    """The checked arguments, or the reason they are refused: exactly the schema's keys, each a string within its
    length bounds and fullmatching its pattern (ASCII)."""
    props = ACTIONS[action][1]
    if not isinstance(args, dict) or set(args) != set(props):
        got = sorted(args) if isinstance(args, dict) else type(args).__name__
        return f"expected arguments {sorted(props)}, got {got}"
    for key, schema in props.items():
        value = args[key]
        if not isinstance(value, str):
            return f"argument {key!r} is not a string"
        if len(value) < schema.get("minLength", 0) or len(value.encode("utf-8", "replace")) > schema.get(
                "maxLength", XML_CAP):
            return f"argument {key!r} is empty or too long"
        if "pattern" in schema and re.fullmatch(schema["pattern"], value, re.ASCII) is None:
            return f"argument {key!r} does not match {schema['pattern']}"
        if key != "xml" and (re.search(r"[\x00-\x1f\x7f]", value) or any(
                seg in (".", "..") for seg in value.split("\\"))):
            return f"argument {key!r} holds a control character or a '.'/'..' segment"
    return _uri_ok(args) or dict(args)


# Export-ScheduledTask's default namespace, duplicated from gavel/change/rows.py::TASK_NS (import contract 3: no
# gavel.change here), in Clark notation; keep the two equal.
_TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


def _uri_ok(args: dict[str, str]) -> str | None:
    """None when the XML parses (no DTD) and its RegistrationInfo/URI, if any, names exactly path+name; else why not."""
    if re.search(r"<!(DOCTYPE|ENTITY)", args["xml"], re.IGNORECASE):
        return "argument 'xml' holds a DTD"
    try:
        root = ET.fromstring(args["xml"])
    except ET.ParseError as e:
        return f"argument 'xml' does not parse: {e}"
    uri = root.find(f"{_TASK_NS}RegistrationInfo/{_TASK_NS}URI")
    uri = uri if uri is not None else root.find("RegistrationInfo/URI")
    if uri is not None and (uri.text or "") != args["path"] + args["name"]:
        return "argument 'xml' RegistrationInfo/URI does not name path+name"
    return None


def _text(text: str, *, error: bool = False) -> CallToolResult:
    content = [TextContent(type="text", text=text)]
    return CallToolResult(content=content, is_error=True) if error else CallToolResult(content=content)


def _answer(r: PsResult) -> CallToolResult:
    if r.fault is not None:
        detail = f"{r.error['type']} {r.error['id']}" if r.error else r.stderr.strip()[-500:]
        return _text(f"{r.fault}: {detail}", error=True)
    if not isinstance(r.value, list) or len(r.value) != 1 or not isinstance(r.value[0], dict):
        return _text("bad_shape: expected one result object", error=True)
    return _text(json.dumps(r.value[0], ensure_ascii=False, separators=(",", ":")))


def build_server(
    shell: Shell = "powershell",
    pwsh_path: str | None = None,
    *,
    runner: Callable[..., PsResult],
    list_only: bool = False,
    marker: Path = GUEST_MARKER,
) -> Server:
    """The server for one shell. `runner` is required, with no default: only main() passes the real ps.run, so a
    builder reached any other way (an alias, getattr, importlib) without a runner is a TypeError, never the real
    runner; tests pass a fake. With list_only every call is refused and nothing runs; otherwise `marker` must exist
    (the guest's), or ActionsRefused is raised."""
    if not list_only and not Path(marker).is_file():
        raise ActionsRefused(f"no guest marker at {marker}: gavel-actions runs actions only on the guest")
    listed = ListToolsResult(tools=tools())

    async def on_list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return listed

    async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        name = params.name
        action = name[len(PREFIX):] if name.startswith(PREFIX) else None
        if action not in ACTIONS:
            return _text(f"bad_arg: no such action tool: {name!r}", error=True)
        if list_only:
            return _text(LIST_ONLY_REFUSAL, error=True)
        args = check_args(action, dict(params.arguments or {}))
        if isinstance(args, str):
            return _text(f"bad_arg: {args}", error=True)
        call = functools.partial(runner, action, args, timeout_s=TIMEOUT_S, shell=shell, pwsh_path=pwsh_path,
                                 scripts_root=ACTION_SCRIPTS_ROOT)
        try:
            r = await anyio.to_thread.run_sync(call)
        except ValueError as exc:  # the command line would exceed the Windows limit (F9): nothing ran
            return _text(f"too_long: {exc}", error=True)
        return _answer(r)

    return Server(SERVER_NAME, version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def init_options(server: Server) -> InitializationOptions:
    return server.create_initialization_options(NotificationOptions())


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m gavel.windows.actions", description="the gavel-actions MCP server")
    p.add_argument("--shell", choices=("powershell", "pwsh"), required=True)
    p.add_argument("--pwsh-path", default=None, help="absolute path to pwsh, resolved by the parent (required for pwsh)")
    p.add_argument("--list-only", action="store_true", help="list the tools; refuse every call and run nothing")
    return p


def main(argv: list[str] | None = None) -> None:
    parser = _parser()
    a = parser.parse_args(argv)
    if a.shell == "pwsh" and not a.list_only and not (a.pwsh_path and Path(a.pwsh_path).is_absolute()):
        parser.error("--shell pwsh needs an absolute --pwsh-path")
    if a.shell == "powershell" and a.pwsh_path is not None:
        parser.error("--pwsh-path is only for --shell pwsh")
    from mcp.server.stdio import stdio_server

    # The one place the real runner is passed (a static test holds this); ActionsRefused without the guest marker.
    server = build_server(a.shell, a.pwsh_path, runner=run, list_only=a.list_only)

    async def serve() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, init_options(server))

    anyio.run(serve)


if __name__ == "__main__":
    sys.exit(main())

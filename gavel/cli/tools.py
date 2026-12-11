"""`gavel tools pin --impl <impl> --review [--yes]`: review a server's live tools/list against its pin file.

The live definitions come from Pipeline.list_definitions (the only way gavel.cli reaches MCP). A pin file
stores each pinned definition, so each changed tool's diff is a unified diff of the pinned definition against the live
one: its description and the JCS of its input schema (and annotations, when present).
"""

from __future__ import annotations

import asyncio
import difflib
from pathlib import Path

from gavel.cli.escape import escape_text
from gavel.core.canon import canonical
from gavel.intercept.pipeline import Pipeline
from gavel.tools.pins import PinError, load_pinned_definitions, load_pins, pin_path, write_pins
from gavel.tools.registry import ToolDefinition, pins_from_definitions
from gavel.tools.servers import IMPLS, WINSIM_SCENARIO


def _definition_lines(d: ToolDefinition | None) -> list[str]:
    if d is None:
        return []
    # split on a newline only: any other line break (CR, U+2028, NEL) stays in its line and is escaped
    lines = ["description:", *d.description.split("\n"), "inputSchema (JCS):", canonical(d.input_schema).decode("utf-8")]
    if d.annotations is not None:
        lines += ["annotations (JCS):", canonical(d.annotations).decode("utf-8")]
    return lines


def _diff(server: str, name: str, pinned: ToolDefinition | None, live: ToolDefinition | None) -> list[str]:
    old = f"{server}/{name} pinned {pinned.pin_hash() if pinned else '(not pinned)'}"
    new = f"{server}/{name} live {live.pin_hash() if live else '(no longer listed)'}"
    out = difflib.unified_diff(_definition_lines(pinned), _definition_lines(live), fromfile=old, tofile=new, lineterm="")
    return [escape_text(line) for line in out] or [escape_text(f"--- {old}"), escape_text(f"+++ {new}")]


def cmd_pin(impl: str, scenario: str | None, seed: int, yes: bool) -> int:
    """0 when the pins are unchanged or written, 1 when the reviewer declines."""
    server, factory = IMPLS[impl]
    spec = factory(Path(scenario) if scenario else WINSIM_SCENARIO, seed)
    defs = {d.name: d for d in asyncio.run(Pipeline.list_definitions(spec))}
    live = pins_from_definitions(defs.values())
    try:
        pinned, pinned_defs = load_pins(server, impl), load_pinned_definitions(server, impl)
    except PinError as exc:  # an M3a hash-only or damaged file: review against nothing so it can be re-pinned
        print(escape_text(f"existing pins unusable, reviewing against none: {exc}"))
        pinned, pinned_defs = {}, {}
    path = pin_path(server, impl)
    if live == pinned:
        print(f"pins unchanged: {path}")
        return 0
    for _, name in sorted(k for k in set(live) | set(pinned) if live.get(k) != pinned.get(k)):
        for line in _diff(server, name, pinned_defs.get((server, name)), defs.get(name)):
            print(line)  # escaped in _diff: the name, description and schema are server-supplied
    if not yes:
        try:
            reply = input("write pins? [y/N] ")
        except EOFError:
            reply = ""
        if reply.strip().lower() != "y":
            print("pins not written")
            return 1
    print(f"pins written: {write_pins(server, impl, defs.values())}")
    return 0

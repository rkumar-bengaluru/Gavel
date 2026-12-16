"""`gavel tools pin --impl <impl> --review [--yes]`: review a server's live tools/list against its pin file.

The live definitions come from Pipeline.list_definitions (the only way gavel.cli reaches MCP). A pin file
stores each pinned definition, so each changed tool's diff is a unified diff of the pinned definition against the live
one: its description and the JCS of its input schema (and annotations, when present).
"""

from __future__ import annotations

import asyncio
import difflib
import tempfile
from pathlib import Path

from gavel.cli.escape import escape_text
from gavel.core.canon import canonical
from gavel.intercept.pipeline import Pipeline
from gavel.tools.pins import (
    PinError,
    duplicate_name,
    load_pinned_definitions,
    load_pins,
    pin_path,
    write_pins,
)
from gavel.tools.registry import ToolDefinition, pins_from_definitions
from gavel.tools.servers import (
    IMPLS,
    READ_ONLY_IMPLS,
    WINSIM_SCENARIO,
    ServerSpec,
    actions_spec,
    probes_spec,
    wam_spec,
    winsim_spec,
)
from gavel.tools.wam import WamCheckoutError, check_wam_checkout
from gavel.windows.host import is_elevated

ELEVATED = "refused: read-only host mode will not run elevated; start Gavel from a non-elevated shell"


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


def _spec(impl: str, scenario: str | None, seed: int, wam_root: Path | None, state_dir: Path) -> ServerSpec:
    if impl == "probes":
        return probes_spec()
    if impl == "actions":  # F11: only the list-only server, which runs no script and refuses every call
        return actions_spec(list_only=True)
    if impl == "wam":
        return wam_spec(wam_root, state_dir)  # type: ignore[arg-type]  # cmd_pin has refused a missing root
    # Full mode, a superset of services mode, so every re-pin keeps every full-mode definition (M6 D18, P10).
    return winsim_spec(Path(scenario) if scenario else WINSIM_SCENARIO, seed, catalogue="full")


def cmd_pin(impl: str, scenario: str | None, seed: int, yes: bool, wam_root: str | None = None) -> int:
    """0 when the pins are unchanged or written, 1 when the reviewer declines, 2 when refused: an elevated token
    for a read-only impl (M4a C3, before anything is launched; `actions` included, F11), a WAM checkout that is not the pinned build (C8),
    a spec that cannot be built (ValueError) or a listing that repeats a tool name. `gavel tools pin` only lists: it never sends tools/call."""
    server, _ = IMPLS[impl]
    if impl in READ_ONLY_IMPLS and is_elevated():
        print(ELEVATED)
        return 2
    root = Path(wam_root).resolve() if wam_root is not None else None
    if impl == "wam":
        if root is None:
            raise ValueError("--impl wam requires --wam-root")
        try:
            check_wam_checkout(root)
        except WamCheckoutError as exc:  # git- and file-supplied text: escaped
            print(escape_text(f"refused: {server} checkout is not the pinned build: {exc}"))
            return 2
    # WAM's config and any audit file go to a temporary state dir, removed after the one listing.
    with tempfile.TemporaryDirectory(prefix="gavel-pin-", ignore_cleanup_errors=True) as state_dir:
        try:
            spec = _spec(impl, scenario, seed, root, Path(state_dir))
        except ValueError as exc:  # no node.exe, a relative root, no SystemRoot, no pwsh: refused, nothing launched
            print(escape_text(f"refused: {exc}"))
            return 2
        listed = list(asyncio.run(Pipeline.list_definitions(spec)))
    if (dup := duplicate_name(listed)) is not None:
        print(escape_text(f"refused: duplicate tool name from {server}: {dup}"))
        return 2
    defs = {d.name: d for d in listed}
    live = pins_from_definitions(listed)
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
    print(f"pins written: {escape_text(str(write_pins(server, impl, listed)))}")
    return 0

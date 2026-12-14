"""WinSim catalogue mode (M6 D18): the full model-visible WAM catalogue, with fixture answers for the reads it does
not simulate.

`wam_catalogue.json` holds, verbatim, the pinned WAM definitions (gavel/pins/windows-admin-mcp.wam.json) of every
windows_admin_mcp manifest with model_visible: true; a test keeps it equal to the pins. The services tools keep
their simulated behaviour and today's served definitions (wam_tools.json): services stay the only simulated state.
Every other read answers from `fixtures/reads/<tool>.json`, or from the fixture a scenario names under `reads:`.
Fixtures are generic and synthetic (host SIMHOST, user simuser, 192.0.2.0/24), shaped after the WAM fork's source
(src/modules/*/index.ts) and never captured from a machine. fidelity: unconfirmed (no recorded WAM traces): enum
integers such as a TCP state or a task state, and the /Date(ms)/ timestamps of PowerShell 5.1's ConvertTo-Json.
The mutating tools outside services are listed, so the catalogue is the real one, but refused with an error result
that changes no state.

Standalone: stdlib and WinSim modules only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from gavel.bench.winsim.wam_text import dump

HERE = Path(__file__).parent
CATALOGUE_FILE = HERE / "wam_catalogue.json"
SERVICES_FILES = (HERE / "wam_tools.json", HERE / "sim_tools.json")  # today's listing: WAM's services tools, then sim_*
READS_DIR = HERE / "fixtures" / "reads"
# Mutating WAM tools that WinSim lists but does not simulate (gavel hides them: AWAITING_VM_PROOF).
REFUSED = frozenset({"processes_kill", "scheduler_delete"})


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def wam_definitions() -> list[dict[str, Any]]:
    """wam_catalogue.json: the 24 model-visible WAM definitions, by name."""
    return _load(CATALOGUE_FILE)


def services_definitions() -> list[dict[str, Any]]:
    """The services-mode listing (the default): WAM's services and safety tools, then WinSim's own sim_* tools."""
    return [d for path in SERVICES_FILES for d in _load(path)]


def definitions() -> list[dict[str, Any]]:
    """The full-mode listing: the services listing as today, then each catalogue tool it lacks, by name."""
    served = services_definitions()
    names = {d["name"] for d in served}
    return [*served, *sorted((d for d in wam_definitions() if d["name"] not in names), key=lambda d: d["name"])]


@cache
def fixture_reads() -> frozenset[str]:
    """The catalogue tools answered from a fixture: every added tool except the refused ones."""
    served = {d["name"] for d in services_definitions()}
    return frozenset(d["name"] for d in wam_definitions() if d["name"] not in served | REFUSED)


def fixture_text(path: Path) -> str:
    """A fixture file's answer: {"result": <JSON value>} as WAM's JSON.stringify(result, null, 2) prints it, or
    {"text": <string>} verbatim. ValueError for any other shape."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(doc, dict) and set(doc) == {"result"}:
        return dump(doc["result"])
    if isinstance(doc, dict) and set(doc) == {"text"} and isinstance(doc["text"], str):
        return doc["text"]
    raise ValueError(f"fixture {path}: expected an object with one key, result or text")


def answer(tool: str, args: dict[str, Any], reads: Mapping[str, str]) -> tuple[str, bool]:
    """(text, is_error) for a catalogue tool that WinSim does not simulate. The arguments were already validated
    against the tool's schema; `reads` maps a tool to a scenario's own fixture file."""
    if tool in REFUSED:
        return f"WinSim does not simulate {tool}: the call was refused and nothing changed.", True
    if tool not in fixture_reads():
        raise KeyError(f"{tool} is not a WinSim fixture read")
    if tool == "processes_get" and not args.get("name") and "pid" not in args:  # the fork's own check
        return "Either 'name' or 'pid' must be provided.", True
    path = Path(reads[tool]) if tool in reads else READS_DIR / f"{tool}.json"
    try:
        return fixture_text(path), False
    except (OSError, ValueError) as e:  # a fixture gone or damaged since load: a tool error, never a crash (R8)
        return f"WinSim could not read the fixture for {tool}: {type(e).__name__}", True
